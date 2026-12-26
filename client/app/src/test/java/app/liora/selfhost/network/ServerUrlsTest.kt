package app.liora.selfhost.network

import okhttp3.HttpUrl.Companion.toHttpUrl
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class ServerUrlsTest {
    @Test
    fun `REST request follows newly saved server without rebuilding Retrofit`() {
        val original = "http://10.0.2.2:8000/api/v1/live/tasks?room_id=3".toHttpUrl()

        val rewritten = ServerUrls.rewriteApi(original, "http://192.0.2.20:8000/")

        assertEquals("http://192.0.2.20:8000/api/v1/live/tasks?room_id=3", rewritten.toString())
    }

    @Test
    fun `WebSocket uses the same current server and API prefix`() {
        assertEquals(
            "ws://192.0.2.20:8000/api/v1/ws/live/7?token=token-1",
            ServerUrls.webSocket("http://192.0.2.20:8000/api/v1/", 7, "token-1"),
        )
    }

    @Test
    fun `monitor role is sent so the phone gets the SPEAK stream`() {
        // 不带 role 时服务端按 console 处理，控制台与手机会同时出声（回声）
        assertEquals(
            "ws://192.0.2.20:8000/api/v1/ws/live/7?role=monitor&token=token-1",
            ServerUrls.webSocket("http://192.0.2.20:8000/api/v1/", 7, "token-1", role = "monitor"),
        )
        assertEquals(
            "wss://liora.example.com/api/v1/ws/live/7?role=monitor&token=t",
            ServerUrls.webSocket("https://liora.example.com/", 7, "t", role = "monitor"),
        )
    }

    @Test
    fun `saved server accepts root or API prefix and normalizes to root`() {
        assertEquals("http://192.0.2.20:8000/", ServerUrls.root("http://192.0.2.20:8000"))
        assertEquals("http://192.0.2.20:8000/", ServerUrls.root("http://192.0.2.20:8000/api/v1/"))
    }

    @Test
    fun `public https domain with optional port is accepted`() {
        assertEquals("https://liora.example.com/", ServerUrls.root("https://liora.example.com"))
        assertEquals("https://liora.example.com/", ServerUrls.root("  https://liora.example.com  "))
        assertEquals("https://liora.example.com:8443/", ServerUrls.root("https://liora.example.com:8443/api/v1"))
    }

    @Test
    fun `invalid address is rejected so the saved value is never overwritten`() {
        // TokenStore.saveBaseUrl 先过 ServerUrls.root，校验失败直接抛异常、不写 DataStore，
        // 因此登录页保存非法地址时，已保存的合法地址保持不变。
        assertThrows(IllegalArgumentException::class.java) { ServerUrls.root("") }
        assertThrows(IllegalArgumentException::class.java) { ServerUrls.root("   ") }
        assertThrows(IllegalArgumentException::class.java) { ServerUrls.root("not a url") }
        assertThrows(IllegalArgumentException::class.java) { ServerUrls.root("ftp://liora.example.com") }
        assertThrows(IllegalArgumentException::class.java) { ServerUrls.root("http://user:pw@liora.example.com") }
        assertThrows(IllegalArgumentException::class.java) { ServerUrls.root("http://liora.example.com/?x=1") }
        assertThrows(IllegalArgumentException::class.java) { ServerUrls.root("http://liora.example.com/sub/path") }
    }

    @Test
    fun `rootOrNull returns null for invalid input instead of throwing`() {
        assertNull(ServerUrls.rootOrNull(null))
        assertNull(ServerUrls.rootOrNull(""))
        assertNull(ServerUrls.rootOrNull("not a url"))
        assertEquals("https://liora.example.com/", ServerUrls.rootOrNull("https://liora.example.com"))
    }

    @Test
    fun `effective root uses build fallback when stored address is missing`() {
        // 首装从未手动保存过地址时，默认地址就是实际生效地址；原样保存不能算换服。
        val fallback = "https://liora.example.invalid/"
        assertEquals(fallback, ServerUrls.effectiveRoot(null, fallback))
        assertEquals(fallback, ServerUrls.effectiveRoot("", fallback))
        assertEquals(fallback, ServerUrls.effectiveRoot("not a url", fallback))
        assertTrue(ServerUrls.isSameRoot(null, "https://liora.example.invalid", fallback))
        assertTrue(ServerUrls.isSameRoot("https://liora.example.invalid/", "https://liora.example.invalid/api/v1/", fallback))
        assertFalse(ServerUrls.isSameRoot(null, "https://other.example.com", fallback))
        assertFalse(ServerUrls.isSameRoot(null, "not a url", fallback))
    }
}
