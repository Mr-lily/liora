package app.liora.selfhost.player

import app.liora.selfhost.data.AuthSnapshot
import app.liora.selfhost.live.QueueItem
import app.liora.selfhost.live.SessionKey
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.runBlocking
import org.junit.Assert.*
import app.liora.selfhost.network.FixtureHttp
import app.liora.selfhost.network.FixtureReply
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import okhttp3.ResponseBody.Companion.toResponseBody
import java.io.File
import java.io.IOException
import java.net.URI
import java.security.MessageDigest

/** Tests the same session-aware resolve entry used by AudioPlayerService. Loopback HTTP only; no provider or device. */
class AudioUrlResolverTest {
    @get:Rule val temp = TemporaryFolder()
    private val session = SessionKey(7L, 1L, 3)
    private val item = QueueItem("重复的一句话", "anchor", "loop", 0, 17, 1L, sessionKey = session)
    private lateinit var http: FixtureHttp
    private lateinit var origin: File
    private lateinit var cache: File
    private lateinit var snapshot: AuthSnapshot
    private lateinit var resolver: AudioUrlResolver
    private var revision = "v1.3"
    private var calls = 0
    private var reply: suspend () -> String = { error("unexpected synthesize request") }

    @Before fun setUp() {
        http = FixtureHttp()
        origin = temp.newFolder("versions")
        cache = temp.newFolder("phone-cache")
        snapshot = AuthSnapshot(session.identityEpoch, http.origin, "test")
        resolver = AudioUrlResolver(
            readSnapshot = { snapshot },
            synthesizeUrl = { text, voice, tag ->
                assertEquals(item.text, text)
                assertEquals(item.voiceId, voice)
                assertEquals(session.identityEpoch, tag.epoch)
                calls++
                reply()
            },
            cacheDir = { cache },
            warn = {},
            currentRevision = { tag -> assertEquals(session.identityEpoch, tag.epoch); revision },
        )
    }

    @After fun stopFixture() = http.close()
    private fun source(name: String, body: String): File = File(origin, name).apply {
        writeText(body)
        http.route("/static/audio/" + name) { _, _ ->
            if (isFile) FixtureReply(readBytes()) else FixtureReply(byteArrayOf(), code = 404)
        }
    }
    private fun local(url: String?) = File(URI(requireNotNull(url)))

    // A real nonempty entry left by the old root + voice + text cache.
    private fun seedLegacy() {
        fun hash(s: String) = MessageDigest.getInstance("SHA-256").digest(s.toByteArray())
            .joinToString("") { "%02x".format(it) }
        val oldKey = hash("${hash(snapshot.root).take(12)}|${item.voiceId}|${item.text}")
        File(cache, "$oldKey.wav").writeText("stale")
    }

    @Test fun unchangedTextAndVoiceUseTheLatestServerVersionAndReuseOnlyThatVersion() = runBlocking {
        seedLegacy()
        source("settings-one.wav", "old speed")
        val changed = source("settings-two.wav", "new speed")
        var answer = "settings-one.wav"
        reply = { answer }
        val first = local(resolver.resolve(item, session))
        assertEquals("old speed", first.readText())
        answer = "settings-two.wav"
        val second = local(resolver.resolve(item, session))
        assertNotEquals(first, second)
        assertEquals("new speed", second.readText())
        // The version lookup must still happen; the bytes must not be fetched again.
        assertTrue(changed.delete())
        assertEquals(second, local(resolver.resolve(item, session)))
        assertEquals(3, calls)
    }

    @Test fun preparedAndFallbackShareTheSameVersionWithoutAnotherDownload() = runBlocking {
        val media = source("prepared.wav", "published")
        val prepared = item.copy(audioUrl = http.origin + "static/audio/" + media.name)
        val first = local(resolver.resolve(prepared, session))
        assertEquals("published", first.readText())
        assertEquals(0, calls)
        assertTrue(media.delete())
        reply = { "prepared.wav" }
        assertEquals(first, local(resolver.resolve(item, session)))
        assertEquals(first, local(resolver.resolve(prepared, session)))
        assertEquals(1, calls)
    }

    @Test fun pendingOldSpeedDoesNotBypassCurrentVersionEvenIfAlreadyDownloaded() = runBlocking {
        source("prepared.wav", "speed 1.3")
        source("current.wav", "speed 1.2")
        val prepared = item.copy(audioUrl = "prepared.wav", audioRevision = "v1.3")
        assertTrue(resolver.prefetch(prepared, session))
        assertEquals("speed 1.3", local(resolver.resolve(prepared, session)).readText())
        assertEquals(0, calls)
        revision = "v1.2"
        reply = { "current.wav" }
        assertEquals("speed 1.2", local(resolver.resolve(prepared, session)).readText())
        assertEquals(1, calls)
    }

    @Test fun changeDuringRenderRetriesOneRevisionConflictButNeverLoops() = runBlocking {
        source("new.wav", "new speed")
        fun conflict() = retrofit2.HttpException(retrofit2.Response.error<String>(409, "changed".toResponseBody()))
        reply = { if (calls == 1) throw conflict() else "new.wav" }
        assertEquals("new speed", local(resolver.resolve(item, session)).readText())
        assertEquals(2, calls)
        reply = { throw conflict() }
        assertNull(resolver.resolve(item, session))
        assertEquals(4, calls)
    }

    @Test fun synthesisFailureOrMissingFileNeverResurrectsOldAudio() = runBlocking {
        seedLegacy()
        reply = { throw IOException("lookup unavailable") }
        assertNull(resolver.resolve(item, session))
        reply = { "missing.wav" }
        assertNull(resolver.resolve(item, session))
        // Failed prefetch never hands a raw transport URL to the player.
        assertNull(resolver.resolve(item.copy(audioUrl = "missing.wav"), session))
        assertEquals(3, calls)
    }

    @Test fun malformedPreparedUrlFallsBackToCurrentSynthesisVersion() = runBlocking {
        source("fresh.ogg", "fresh")
        reply = { "fresh.ogg" }
        val result = local(resolver.resolve(item.copy(audioUrl = "broken uri"), session))
        assertEquals("fresh", result.readText())
        assertEquals("ogg", result.extension)
        assertEquals(1, calls)
    }

    @Test fun redirectDoesNotBecomeAPlayerOrExternalRequest() = runBlocking {
        var followed = false
        http.route("/static/audio/redirect.wav") { _, _ -> FixtureReply(byteArrayOf(), code = 302, redirect = "/target") }
        http.route("/target") { _, _ -> followed = true; FixtureReply("not returned".toByteArray()) }
        reply = { "redirect.wav" }
        assertNull(resolver.resolve(item, session))
        assertNull(resolver.resolve(item.copy(audioUrl = "redirect.wav"), session))
        assertFalse(followed)
        assertEquals(2, calls)
    }

    @Test fun inactiveIdentityAndWrongSessionDoNotLookUpAudio() = runBlocking {
        assertNull(resolver.resolve(item, session.copy(identityEpoch = 8L)))
        assertNull(resolver.resolve(item, session.copy(epoch = 2L)))
        snapshot = AuthSnapshot(session.identityEpoch, snapshot.root, null)
        assertNull(resolver.resolve(item, session))
        assertEquals(0, calls)
    }

    @Test fun synthesisCancellationIsPropagatedEvenIfOldAudioIsPresent() {
        seedLegacy()
        reply = { throw CancellationException("stopped") }
        assertThrows(CancellationException::class.java) { runBlocking { resolver.resolve(item, session) } }
        assertEquals(1, calls)
    }
}
