package app.liora.selfhost.ui.screen

import app.liora.selfhost.data.AuthSnapshot
import app.liora.selfhost.data.VoiceCloneClaim
import app.liora.selfhost.data.VoiceCloneJournal
import app.liora.selfhost.data.voiceCloneOwner
import app.liora.selfhost.di.NetworkModule
import app.liora.selfhost.network.IdentityTag
import app.liora.selfhost.network.VoiceOut
import java.io.ByteArrayInputStream
import java.net.SocketTimeoutException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import okio.Buffer
import org.junit.Assert.*
import org.junit.Test
import retrofit2.HttpException

class VoiceCloneTest {
    private val voice = VoiceOut(id = 7, name = "我的合成测试音色", provider_voice_id = "fake", is_cloned = true, status = "pending")

    @Test fun nameAndFormatFollowAudioLimits() {
        assertEquals("试音", voiceCloneName(" 试音 "))
        assertNull(voiceCloneName("  "))
        assertEquals("😀".repeat(40), voiceCloneName("😀".repeat(40)))
        assertNull(voiceCloneName("😀".repeat(41)))
        assertEquals("录音.M4A", describeVoiceSample("录音.M4A", null).displayName)
        assertThrows(VoiceInputException::class.java) { describeVoiceSample("video.mp4", null) }
        assertThrows(VoiceInputException::class.java) { describeVoiceSample("too-big.mp3", MAX_VOICE_SAMPLE_BYTES.toLong() + 1) }
        assertThrows(VoiceInputException::class.java) { describeVoiceSample("empty.wav", 0L) }
    }

    @Test fun boundsStreamWhenMetadataHasNoSize() {
        assertEquals(MAX_VOICE_SAMPLE_BYTES, readVoiceSample(ByteArray(MAX_VOICE_SAMPLE_BYTES).inputStream()).size)
        val big = ByteArrayInputStream(ByteArray(MAX_VOICE_SAMPLE_BYTES + 50))
        assertThrows(VoiceInputException::class.java) { readVoiceSample(big) }
        assertEquals(49, big.available())
        assertThrows(VoiceInputException::class.java) { readVoiceSample(ByteArray(0).inputStream()) }
        assertThrows(VoiceInputException::class.java) { readVoiceSample(ByteArray(1023).inputStream()) }
    }

    @Test fun retrofitWireContractWithoutNetwork() = runBlocking {
        val requests = mutableListOf<Pair<Request, String>>()
        val client = OkHttpClient.Builder().addInterceptor { chain ->
            val request = chain.request()
            val buf = Buffer().also { sink -> request.body?.writeTo(sink) }
            requests += request to buf.readUtf8()
            Response.Builder()
                .request(request).protocol(Protocol.HTTP_1_1).code(200).message("OK")
                .body("""{"id":7,"name":"夹具","provider_voice_id":"fake","status":"pending","is_cloned":true}"""
                    .toResponseBody("application/json".toMediaType()))
                .build()
        }.build()
        val api = NetworkModule.provideApi(NetworkModule.provideRetrofit(client))
        val input = describeVoiceSample("不传真实文件名.WAV", null)
        val bytes = ByteArray(1024) { 'a'.code.toByte() }
        val result = api.createVoiceClone("新音色", makeVoiceCloneUpload(input, bytes), IdentityTag(3))
        assertTrue(result.is_cloned)
        assertEquals(7, result.id)
        api.refreshVoiceClone(7, IdentityTag(3))
        assertEquals(2, requests.size)
        val (create, payload) = requests[0]
        val (refresh, refreshBody) = requests[1]
        assertEquals("POST", create.method)
        assertEquals("/api/v1/voice/clone", create.url.encodedPath)
        assertEquals("新音色", create.url.queryParameter("name"))
        assertEquals(IdentityTag(3), create.tag(IdentityTag::class.java))
        assertTrue(create.body!!.isOneShot())
        assertTrue(create.body!!.contentType().toString().startsWith("multipart/form-data"))
        assertTrue(payload.contains("name=\"file\"; filename=\"reference.wav\""))
        assertTrue(payload.contains("Content-Type: audio/wav"))
        assertFalse(payload.contains("不传真实文件名"))
        assertEquals("POST", refresh.method)
        assertEquals("/api/v1/voice/7/refresh", refresh.url.encodedPath)
        assertEquals(IdentityTag(3), refresh.tag(IdentityTag::class.java))
        assertTrue(refreshBody.isEmpty())
    }

    @Test fun noTransmissionIfReceiptCannotBeSavedOrIdentityChanged() = runBlocking {
        val journal = FakeJournal(writeSucceeds = false)
        var calls = 0
        assertEquals(VoiceCloneResult.RecordFailed, submitVoiceCloneOnce(journal, "same", { true }) { calls++; voice })
        journal.writeSucceeds = true
        var checks = 0
        assertEquals(VoiceCloneResult.Stale, submitVoiceCloneOnce(journal, "same", { ++checks == 1 }) { calls++; voice })
        assertEquals(0, calls)
        assertNull(journal.pending("same"))
    }

    @Test fun timeoutDoesNotClearReceiptAndBlocksAnotherPost() = runBlocking {
        val journal = FakeJournal()
        assertEquals(VoiceCloneResult.Unresolved, submitVoiceCloneOnce(journal, "same", { true }) {
            assertNotNull(journal.pending("same"))
            throw SocketTimeoutException()
        })
        assertNotNull(journal.pending("same"))
        var repeated = 0
        assertEquals(VoiceCloneResult.Unresolved, submitVoiceCloneOnce(journal, "same", { true }) {
            repeated++
            voice
        })
        assertEquals(0, repeated)
        assertNull(journal.pending("other"))
    }

    @Test fun successAndDefiniteRejectedClearOnlyTheirReceipt() = runBlocking {
        val journal = FakeJournal()
        assertEquals(VoiceCloneResult.Created(voice, false), submitVoiceCloneOnce(journal, "same", { true }) { voice })
        assertNull(journal.pending("same"))
        val refused = submitVoiceCloneOnce(journal, "same", { true }) { throw http(422) }
        assertTrue(refused is VoiceCloneResult.Rejected)
        assertNull(journal.pending("same"))
    }

    @Test fun serverFailureAndRequestTimeoutRemainUnconfirmed() = runBlocking {
        for (status in listOf(408, 499, 502)) {
            val journal = FakeJournal()
            assertEquals(VoiceCloneResult.Unresolved, submitVoiceCloneOnce(journal, "same", { true }) { throw http(status) })
            assertNotNull(journal.pending("same"))
        }
    }

    @Test fun cancelAfterDispatchKeepsAccountScopedReceipt() = runBlocking {
        val journal = FakeJournal()
        val opened = CompletableDeferred<Unit>()
        val keepBlocked = CompletableDeferred<VoiceOut>()
        val job = launch {
            submitVoiceCloneOnce(journal, "same", { true }) {
                opened.complete(Unit)
                keepBlocked.await()
            }
        }
        opened.await()
        job.cancelAndJoin()
        assertNotNull(journal.pending("same"))
        assertNull(journal.pending("other"))
        assertFalse(journal.clear("same", "different attempt"))
    }

    @Test fun accountReceiptKeySurvivesReloginButNotAccountOrServerChange() {
        val a = voiceCloneOwner(AuthSnapshot(1, "https://example.invalid/", "test", "00000001000"))
        assertNotNull(a)
        assertEquals(a, voiceCloneOwner(AuthSnapshot(2, "https://example.invalid/", "next", "00000001000")))
        assertNotEquals(a, voiceCloneOwner(AuthSnapshot(2, "https://example.invalid/", "next", "00000002000")))
        assertNotEquals(a, voiceCloneOwner(AuthSnapshot(2, "https://other.invalid/", "next", "00000001000")))
        assertNull(voiceCloneOwner(AuthSnapshot(3, "https://example.invalid/", null, "00000001000")))
    }

    private fun http(code: Int) = HttpException(retrofit2.Response.error<VoiceOut>(code, "{}".toResponseBody()))

    private class FakeJournal(private val tickets: MutableMap<String, String> = mutableMapOf(), var writeSucceeds: Boolean = true)
        : VoiceCloneJournal {
        override fun pending(owner: String): String? = tickets[owner]
        override fun claim(owner: String, attempt: String): VoiceCloneClaim {
            if (!writeSucceeds) return VoiceCloneClaim.FAILED
            return if (tickets.putIfAbsent(owner, attempt) == null) VoiceCloneClaim.SAVED else VoiceCloneClaim.EXISTS
        }
        override fun clear(owner: String, attempt: String): Boolean = tickets.remove(owner, attempt)
    }
}
