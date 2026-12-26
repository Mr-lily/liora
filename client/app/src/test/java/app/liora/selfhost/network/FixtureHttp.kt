package app.liora.selfhost.network

import java.net.InetAddress
import java.net.ServerSocket
import java.net.SocketException
import java.util.concurrent.ConcurrentHashMap
import kotlin.concurrent.thread

/** Minimal loopback-only fixed route server. No third-party endpoint or credentials are involved. */
internal data class FixtureReply(val bytes: ByteArray, val type: String = "audio/wav",
    val code: Int = 200, val redirect: String? = null)
internal class FixtureHttp : java.io.Closeable {
    private val server = ServerSocket(0, 16, InetAddress.getByName("127.0.0.1"))
    val origin = "http://127.0.0.1:${server.localPort}/"
    private val routes = ConcurrentHashMap<String, (String, List<String>) -> FixtureReply>()
    @Volatile private var failure: Throwable? = null
    fun route(path: String, reply: (String, List<String>) -> FixtureReply) { routes[path] = reply }
    private val worker = thread(isDaemon = true, name = "local-audio-test") {
        try {
            while (!server.isClosed) {
                server.accept().use { client ->
                    client.soTimeout = 5000
                    val input = client.getInputStream().bufferedReader(Charsets.US_ASCII)
                    val path = input.readLine()?.split(' ')?.getOrNull(1) ?: return@use
                    val headers = mutableListOf<String>()
                    while (true) {
                        val line = input.readLine() ?: break
                        if (line.isEmpty()) break
                        headers.add(line)
                    }
                    val reply = routes[path.substringBefore('?')]?.invoke(path, headers)
                        ?: FixtureReply(byteArrayOf(), "text/plain", 404)
                    val location = reply.redirect?.let { "Location: $it\r\n" }.orEmpty()
                    val head = "HTTP/1.1 ${reply.code} Response\r\nContent-Type: ${reply.type}\r\n" +
                        "Content-Length: ${reply.bytes.size}\r\n${location}Connection: close\r\n\r\n"
                    client.getOutputStream().apply { write(head.toByteArray(Charsets.US_ASCII)); write(reply.bytes); flush() }
                }
            }
        } catch (t: Throwable) { if (t !is SocketException || !server.isClosed) failure = t }
    }
    override fun close() {
        server.close(); worker.join(6000)
        check(!worker.isAlive)
        failure?.let { throw AssertionError("local audio fixture failed", it) }
    }
}
