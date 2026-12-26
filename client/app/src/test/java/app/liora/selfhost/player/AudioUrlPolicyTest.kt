package app.liora.selfhost.player

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class AudioUrlPolicyTest {
    @Test
    fun `cache file uses a stable version identity and the actual format`() {
        val root = "https://one.example.test/"
        val url = "https://cdn.example.test/speech.wav?v=1"
        val name = AudioUrlPolicy.cacheFileName(root, url)
        assertTrue(name.matches(Regex("[a-f0-9]{64}\\.wav")))
        assertEquals(name, AudioUrlPolicy.cacheFileName(root, url))
        assertNotEquals(name, AudioUrlPolicy.cacheFileName(root, url.replace("v=1", "v=2")))
    }

    @Test
    fun `same absolute CDN address does not share files across server roots`() {
        val url = "https://cdn.example.test/audio/a.ogg"
        assertNotEquals(
            AudioUrlPolicy.cacheFileName("https://one.example.test/", url),
            AudioUrlPolicy.cacheFileName("https://two.example.test/", url),
        )
    }

    @Test
    fun `relative audio path uses current base url`() {
        assertEquals(
            "http://192.0.2.20:8000/static/audio/a.wav",
            AudioUrlPolicy.rewriteDownloadUrl(
                "/static/audio/a.wav",
                "http://192.0.2.20:8000/api/v1/",
            ),
        )
    }

    @Test
    fun `loopback ipv4 audio url uses current base authority`() {
        assertEquals(
            "http://192.0.2.20:8000/static/audio/a.mp3?x=1",
            AudioUrlPolicy.rewriteDownloadUrl(
                "http://127.0.0.1:8000/static/audio/a.mp3?x=1",
                "http://192.0.2.20:8000/",
            ),
        )
    }

    @Test
    fun `localhost audio url uses current base scheme authority and port`() {
        assertEquals(
            "https://liora.example.test:9443/static/audio/a.ogg",
            AudioUrlPolicy.rewriteDownloadUrl(
                "http://localhost:8000/static/audio/a.ogg",
                "https://liora.example.test:9443/api/v1",
            ),
        )
    }

    @Test
    fun `external origins are not implicit audio suppliers`() {
        val url = "https://cdn.example.test/audio/a.mp3"
        org.junit.Assert.assertThrows(IllegalArgumentException::class.java) { AudioUrlPolicy.rewriteDownloadUrl(url, "http://192.0.2.20:8000/") }
    }

    @Test
    fun `extension comes from path rather than query string`() {
        assertEquals("wav", AudioUrlPolicy.extensionOf("http://localhost:8000/a.wav?next=.mp3"))
        assertEquals("mp3", AudioUrlPolicy.extensionOf("/static/audio/no-extension"))
    }
}
