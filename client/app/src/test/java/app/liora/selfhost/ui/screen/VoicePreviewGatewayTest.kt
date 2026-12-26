package app.liora.selfhost.ui.screen

import app.liora.selfhost.network.FixtureHttp
import app.liora.selfhost.network.FixtureReply
import java.util.concurrent.CopyOnWriteArrayList
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test
import retrofit2.HttpException
import retrofit2.Retrofit
import retrofit2.converter.kotlinx.serialization.asConverterFactory

/** Real HTTP over loopback only. No account, actual provider, clip or live room is used. */
class VoicePreviewGatewayTest {
    private lateinit var server: FixtureHttp
    private lateinit var root: String
    private lateinit var gateway: VoicePreviewGateway
    private val seen = CopyOnWriteArrayList<Pair<String, Boolean>>()

    @Before fun begin() {
        server = FixtureHttp()
        root = server.origin
        gateway = VoicePreviewGateway(Retrofit.Builder().baseUrl(root)
            .client(OkHttpClient.Builder().addInterceptor { chain ->
                chain.proceed(chain.request().newBuilder().header("X-Test-Api-Only", "present").build())
            }.build())
            .addConverterFactory(Json.asConverterFactory("application/json".toMediaType())).build())
    }
    @After fun end() { server.close() }

    private fun route(path: String, content: String, type: String, code: Int = 200, redirect: String? = null) {
        server.route(path) { uri, headers ->
            seen.add(uri to headers.any { it.startsWith("X-Test-Api-Only:", ignoreCase = true) })
            FixtureReply(content.toByteArray(), type, code, redirect)
        }
    }
    private fun synthesisOk() = route("/api/v1/audio/synthesize",
        """{"url":"/static/audio/sample.wav","duration_ms":300,"sha256":"example"}""", "application/json")

    @Test fun strictPreviewUsesSelectedVoiceThenDownloadsWithoutCredentials() {
        synthesisOk()
        route("/static/audio/sample.wav", "synthetic", "audio/wav")
        assertArrayEquals("synthetic".toByteArray(), runBlocking { gateway.sample(7, root, 3) })
        assertTrue(seen[0].first.contains("voice_id=7"))
        assertTrue(seen[0].first.contains("preview=true"))
        assertTrue(seen[0].second)
        assertEquals("/static/audio/sample.wav" to false, seen[1])
    }

    @Test fun mockRefusalNeverDownloads() {
        route("/api/v1/audio/synthesize", "{}", "application/json", 409)
        val e = assertThrows(HttpException::class.java) { runBlocking { gateway.sample(7, root, 3) } }
        assertEquals(409, e.code())
        assertEquals(1, seen.size)
    }

    @Test fun redirectDoesNotOpenAnotherResource() {
        synthesisOk()
        route("/static/audio/sample.wav", "", "audio/wav", 302, "/other")
        route("/other", "wrong", "audio/wav")
        assertThrows(java.io.IOException::class.java) { runBlocking { gateway.sample(7, root, 3) } }
        assertEquals(2, seen.size)
    }
}
