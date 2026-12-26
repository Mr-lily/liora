package app.liora.selfhost.live

import android.util.Log
import app.liora.selfhost.data.TokenStore
import app.liora.selfhost.network.ClientMessage
import app.liora.selfhost.network.ServerCommand
import app.liora.selfhost.network.ServerUrls
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.serialization.json.Json
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import java.util.concurrent.TimeUnit
import javax.inject.Inject
import javax.inject.Singleton

/** 一次授权会话在内存中绑定的服务器根地址与凭据；toString 不输出令牌。 */
data class SessionEndpoint(
    val identityEpoch: Long,
    val root: String,
    val token: String,
) {
    override fun toString(): String = "SessionEndpoint(epoch=$identityEpoch, root=$root, token=hidden)"
}

enum class DisconnectReason { NORMAL, FAILURE, TIMEOUT, SEND_FAILED, REPLACED }

sealed interface WsEvent {
    data class Open(val generation: Long) : WsEvent
    data class Message(val generation: Long, val command: ServerCommand) : WsEvent
    data class Disconnected(val generation: Long, val reason: DisconnectReason) : WsEvent
}

/** 与自建服务端的唯一 monitor 指令通道；连接绑定本次会话的端点和身份快照。 */
@Singleton
class CommandWsClient @Inject constructor(
    private val store: TokenStore,
    client: OkHttpClient,
) {
    private val json = Json { ignoreUnknownKeys = true }
    private val httpClient = client.newBuilder().readTimeout(0, TimeUnit.SECONDS).build()

    @Volatile
    private var activeSession: ReconnectingCommandSocket? = null

    fun connect(key: SessionKey, endpoint: SessionEndpoint, role: String = "monitor"): Flow<WsEvent> = callbackFlow {
        val events = Channel<WsEvent>(capacity = 256)
        val forward = launch { for (event in events) send(event) }
        lateinit var session: ReconnectingCommandSocket
        session = ReconnectingCommandSocket(
            scope = this,
            requestFactory = { root ->
                Request.Builder().url(ServerUrls.webSocket(root, key.taskId, endpoint.token, role)).build()
            },
            socketFactory = httpClient::newWebSocket,
            onMessage = {},
            onInbound = { generation, raw ->
                decodeServerCommand(
                    json,
                    raw,
                    logError = { message, _ -> safeLog(Log.WARN, "$message len=${raw.length}") },
                )?.let { command -> events.trySend(WsEvent.Message(generation, command)).also {
                    if (it.isFailure && !events.isClosedForSend) {
                        safeLog(Log.WARN, "EVENT_OVERFLOW gen=$generation")
                        session.resync()
                    }
                } }
            },
            onConnected = { generation -> events.trySend(WsEvent.Open(generation)) },
            onDisconnected = { generation, reason -> events.trySend(WsEvent.Disconnected(generation, reason)) },
            onTransportError = { message, _ -> safeLog(Log.WARN, "$message task=${key.taskId}") },
            nowMs = { System.currentTimeMillis() },
            log = { line -> safeLog(Log.DEBUG, line) },
        )
        activeSession = session
        session.updateBaseUrl(endpoint.root)
        awaitClose {
            forward.cancel()
            events.close()
            session.stop()
            if (activeSession === session) activeSession = null
        }
    }

    suspend fun sendManualTrigger(@Suppress("UNUSED_PARAMETER") taskId: Int, text: String) {
        val msg = ClientMessage(type = "MANUAL_TRIGGER", payload = mapOf("text" to text))
        val sent = activeSession?.send(json.encodeToString(ClientMessage.serializer(), msg)) == true
        if (!sent) safeLog(Log.WARN, "WebSocket 尚未连接，人工插播未发送")
    }

    private fun safeLog(level: Int, message: String) {
        runCatching { Log.println(level, "LioraWs", message) }
    }

    @Suppress("unused")
    private suspend fun currentIdentityEpoch(): Long = store.snapshot().identityEpoch
}

/** 可在纯 JVM 下用伪 WebSocket 验证的连接状态机。 */
internal class ReconnectingCommandSocket(
    private val scope: CoroutineScope,
    private val requestFactory: (String) -> Request,
    private val socketFactory: (Request, WebSocketListener) -> WebSocket,
    private val onMessage: (String) -> Unit,
    private val onTransportError: (String, Throwable) -> Unit = { _, _ -> },
    private val pingIntervalMs: Long = PING_INTERVAL_MS,
    private val backoffMs: (Int) -> Long = ::reconnectBackoffMs,
    private val nowMs: () -> Long = { System.currentTimeMillis() },
    private val heartbeatTimeoutMs: Long = HEARTBEAT_TIMEOUT_MS,
    private val onConnected: (Long) -> Unit = {},
    private val onDisconnected: (Long, DisconnectReason) -> Unit = { _, _ -> },
    private val onInbound: ((Long, String) -> Unit)? = null,
    private val log: (String) -> Unit = {},
) {
    private val lock = Any()
    private var running = false
    private var root: String? = null
    private var generation = 0L
    private var retries = 0
    private var socket: WebSocket? = null
    private var reconnectJob: Job? = null
    private var pingJob: Job? = null
    private var lastInboundAt = 0L

    /** 首次调用启动；地址变化时作废旧代际并立即连接新地址。 */
    fun updateBaseUrl(value: String) {
        var oldSocket: WebSocket? = null
        var oldGen = 0L
        var newGen = 0L
        var notify = false
        synchronized(lock) {
            if (running && root == value) return
            notify = running
            running = true
            root = value
            retries = 0
            oldGen = generation
            generation += 1
            newGen = generation
            reconnectJob?.cancel()
            reconnectJob = null
            pingJob?.cancel()
            pingJob = null
            oldSocket = socket
            socket = null
        }
        oldSocket?.cancel()
        if (notify) {
            log("CANCEL gen=$oldGen")
            onDisconnected(oldGen, DisconnectReason.REPLACED)
        }
        open(newGen)
    }

    fun send(text: String): Boolean {
        val (current, gen) = synchronized(lock) { if (running) socket to generation else null to 0L }
        if (current == null) return false
        val ok = runCatching { current.send(text) }.getOrDefault(false)
        if (!ok) {
            disconnected(gen, DisconnectReason.SEND_FAILED)
            return false
        }
        return true
    }

    fun stop() {
        val (old, gen) = synchronized(lock) {
            running = false
            generation += 1
            reconnectJob?.cancel()
            reconnectJob = null
            pingJob?.cancel()
            pingJob = null
            root = null
            val previous = socket
            socket = null
            previous to generation
        }
        old?.cancel()
        log("CANCEL gen=$gen")
    }

    /** 事件通道溢出时要求当前连接重新同步，不启动第二条连接。 */
    fun resync() {
        val gen = synchronized(lock) { if (running) generation else 0L }
        if (gen > 0) disconnected(gen, DisconnectReason.FAILURE)
    }

    private fun open(expectedGeneration: Long) {
        val currentRoot = synchronized(lock) {
            if (!running || generation != expectedGeneration) return
            root ?: return
        }
        val request = try {
            requestFactory(currentRoot)
        } catch (error: Exception) {
            onTransportError("WebSocket 地址创建失败", error)
            disconnected(expectedGeneration, DisconnectReason.FAILURE)
            return
        }
        val listener = object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                if (!isCurrent(expectedGeneration)) return
                synchronized(lock) { lastInboundAt = nowMs() }
                log("OPEN gen=$expectedGeneration atMs=${nowMs()}")
                onConnected(expectedGeneration)
                startHeartbeat(expectedGeneration, webSocket)
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                val accepted = synchronized(lock) {
                    if (!running || generation != expectedGeneration) false
                    else {
                        lastInboundAt = nowMs()
                        log("INBOUND gen=$expectedGeneration atMs=$lastInboundAt len=${text.length}")
                        true
                    }
                }
                if (!accepted) return
                onInbound?.invoke(expectedGeneration, text)
                onMessage(text)
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                disconnected(expectedGeneration, DisconnectReason.NORMAL)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                disconnected(expectedGeneration, DisconnectReason.NORMAL)
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                if (isCurrent(expectedGeneration)) onTransportError("WebSocket 连接失败", t)
                disconnected(expectedGeneration, DisconnectReason.FAILURE)
            }
        }
        val created = try {
            socketFactory(request, listener)
        } catch (error: Exception) {
            onTransportError("WebSocket 创建失败", error)
            disconnected(expectedGeneration, DisconnectReason.FAILURE)
            return
        }
        val obsolete = synchronized(lock) {
            if (!running || generation != expectedGeneration) {
                true
            } else {
                socket = created
                false
            }
        }
        if (obsolete) created.cancel()
    }

    private fun startHeartbeat(expectedGeneration: Long, webSocket: WebSocket) {
        synchronized(lock) {
            if (!running || generation != expectedGeneration) return
            retries = 0
            reconnectJob?.cancel()
            reconnectJob = null
            pingJob?.cancel()
            pingJob = scope.launch {
                while (isActive && isCurrent(expectedGeneration)) {
                    if (!webSocket.send(PING_JSON)) {
                        disconnected(expectedGeneration, DisconnectReason.SEND_FAILED)
                        break
                    }
                    delay(pingIntervalMs)
                    if (!isCurrent(expectedGeneration)) break
                    val elapsed = synchronized(lock) { nowMs() - lastInboundAt }
                    if (elapsed >= heartbeatTimeoutMs) {
                        val lastAt = synchronized(lock) { lastInboundAt }
                        log("TIMEOUT gen=$expectedGeneration lastInboundMs=$lastAt elapsedMs=$elapsed")
                        disconnected(expectedGeneration, DisconnectReason.TIMEOUT)
                        break
                    }
                }
            }
        }
    }

    private fun disconnected(expectedGeneration: Long, reason: DisconnectReason) {
        val oldSocket: WebSocket?
        val attempt: Int
        val waitMs: Long
        val reconnectGeneration: Long
        synchronized(lock) {
            if (!running || generation != expectedGeneration) return
            generation += 1
            oldSocket = socket
            socket = null
            pingJob?.cancel()
            pingJob = null
            retries += 1
            attempt = retries
            waitMs = backoffMs(retries)
            reconnectGeneration = generation
            reconnectJob?.cancel()
            reconnectJob = scope.launch {
                delay(waitMs)
                open(reconnectGeneration)
            }
        }
        oldSocket?.cancel()
        log("CANCEL gen=$expectedGeneration")
        onDisconnected(expectedGeneration, reason)
        log("RECONNECT gen=$reconnectGeneration attempt=$attempt waitMs=$waitMs")
    }

    private fun isCurrent(expectedGeneration: Long): Boolean = synchronized(lock) {
        running && generation == expectedGeneration
    }
}

internal fun decodeServerCommand(
    json: Json,
    raw: String,
    logError: (String, Throwable) -> Unit,
): ServerCommand? = try {
    json.decodeFromString(ServerCommand.serializer(), raw)
} catch (error: Exception) {
    logError("WebSocket 指令解码失败", error)
    null
}

internal fun reconnectBackoffMs(attempt: Int): Long {
    require(attempt > 0) { "attempt 必须从 1 开始" }
    return (1000L shl (attempt - 1).coerceAtMost(5)).coerceAtMost(30_000L)
}

internal const val PING_INTERVAL_MS = 15_000L
internal const val HEARTBEAT_TIMEOUT_MS = 30_000L
internal const val PING_JSON = "{\"type\":\"PING\",\"payload\":{}}"