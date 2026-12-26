package app.liora.selfhost.live

import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException

@OptIn(ExperimentalCoroutinesApi::class)
class CommandWsClientTest {
    @Test
    fun `decode failure is observable through error logger`() {
        var message: String? = null
        var error: Throwable? = null

        val decoded = decodeServerCommand(Json, "{not-json") { logMessage, logError ->
            message = logMessage
            error = logError
        }

        assertNull(decoded)
        assertTrue(message.orEmpty().contains("WebSocket 指令解码失败"))
        assertNotNull(error)
    }

    @Test
    fun `onClosed and onFailure both reconnect after backoff`() = runTest {
        val sockets = mutableListOf<FakeWebSocket>()
        val state = ReconnectingCommandSocket(
            scope = backgroundScope,
            requestFactory = { root -> Request.Builder().url(root).build() },
            socketFactory = { request, listener ->
                FakeWebSocket(request, listener).also(sockets::add)
            },
            onMessage = {},
            backoffMs = { 1_000L },
        )

        state.updateBaseUrl("http://192.0.2.20:8000/")
        runCurrent()
        assertEquals(1, sockets.size)

        sockets[0].listener.onClosed(sockets[0], 1000, "server closed")
        advanceTimeBy(999)
        runCurrent()
        assertEquals(1, sockets.size)
        advanceTimeBy(1)
        runCurrent()
        assertEquals(2, sockets.size)

        sockets[1].listener.onFailure(sockets[1], IOException("network down"), null)
        advanceTimeBy(1_000)
        runCurrent()
        assertEquals(3, sockets.size)
        state.stop()
    }

    @Test
    fun `open socket sends PING every fifteen seconds`() = runTest {
        val sockets = mutableListOf<FakeWebSocket>()
        val state = ReconnectingCommandSocket(
            scope = backgroundScope,
            requestFactory = { root -> Request.Builder().url(root).build() },
            socketFactory = { request, listener ->
                FakeWebSocket(request, listener).also(sockets::add)
            },
            onMessage = {},
        )

        state.updateBaseUrl("http://192.0.2.20:8000/")
        runCurrent()
        val socket = sockets.single()
        socket.listener.onOpen(
            socket,
            Response.Builder()
                .request(socket.request())
                .protocol(Protocol.HTTP_1_1)
                .code(101)
                .message("Switching Protocols")
                .build(),
        )
        runCurrent()
        assertEquals(listOf(PING_JSON), socket.sentText)

        advanceTimeBy(14_999)
        runCurrent()
        assertEquals(1, socket.sentText.size)
        advanceTimeBy(1)
        runCurrent()
        assertEquals(listOf(PING_JSON, PING_JSON), socket.sentText)
        state.stop()
    }

    @Test
    fun `silent server is detected by heartbeat timeout and old socket is cancelled before reconnect`() = runTest {
        val sockets = mutableListOf<FakeWebSocket>()
        val state = ReconnectingCommandSocket(
            scope = backgroundScope,
            requestFactory = { root -> Request.Builder().url(root).build() },
            socketFactory = { request, listener ->
                FakeWebSocket(request, listener).also(sockets::add)
            },
            onMessage = {},
            backoffMs = { 1_000L },
            nowMs = { testScheduler.currentTime },
        )

        state.updateBaseUrl("http://192.0.2.20:8000/")
        runCurrent()
        val first = sockets.single()
        first.listener.onOpen(
            first,
            Response.Builder()
                .request(first.request())
                .protocol(Protocol.HTTP_1_1)
                .code(101)
                .message("Switching Protocols")
                .build(),
        )
        runCurrent()
        assertEquals(listOf(PING_JSON), first.sentText)

        // 15 秒处发第二次 PING，30 秒仍无任何入站消息即判静默超时。
        advanceTimeBy(30_000)
        runCurrent()
        assertEquals(2, first.sentText.size)
        assertEquals(1, first.cancelled)
        assertEquals(1, sockets.size)

        advanceTimeBy(999)
        runCurrent()
        assertEquals(1, sockets.size)
        advanceTimeBy(1)
        runCurrent()
        assertEquals(2, sockets.size)

        // 旧代际迟到的 onFailure 不得再安排第二条重连。
        first.listener.onFailure(first, IOException("late"), null)
        advanceTimeBy(5_000)
        runCurrent()
        assertEquals(2, sockets.size)
        state.stop()
    }

    private class FakeWebSocket(
        private val request: Request,
        val listener: WebSocketListener,
    ) : WebSocket {
        val sentText = mutableListOf<String>()
        var cancelled = 0

        override fun request(): Request = request
        override fun queueSize(): Long = 0L
        override fun send(text: String): Boolean = sentText.add(text)
        override fun send(bytes: ByteString): Boolean = true
        override fun close(code: Int, reason: String?): Boolean = true
        override fun cancel() { cancelled += 1 }
    }
}
