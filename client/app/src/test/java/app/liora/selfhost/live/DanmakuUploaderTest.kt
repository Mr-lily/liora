package app.liora.selfhost.live

import app.liora.selfhost.network.AiliveApi
import app.liora.selfhost.network.DanmakuBatch
import app.liora.selfhost.network.DanmakuItem
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.lang.reflect.Proxy
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

class DanmakuUploaderTest {
    @Test
    fun `old generation cannot leak buffered or late items into new task`() {
        val uploads = LinkedBlockingQueue<Pair<Int, DanmakuBatch>>()
        val api = Proxy.newProxyInstance(
            AiliveApi::class.java.classLoader,
            arrayOf(AiliveApi::class.java),
        ) { _, method, args ->
            if (method.name == "uploadMessages") {
                uploads.add((args!![0] as Int) to (args[1] as DanmakuBatch))
                Unit
            } else {
                throw UnsupportedOperationException(method.name)
            }
        } as AiliveApi
        val uploader = DanmakuUploader(api)
        val oldGeneration = uploader.startLoop(1)
        var currentGeneration = oldGeneration

        try {
            assertTrue(uploader.enqueue(oldGeneration, item("old-buffered")))
            currentGeneration = uploader.startLoop(2)

            assertFalse(uploader.enqueue(oldGeneration, item("old-late")))
            assertTrue(uploader.enqueue(currentGeneration, item("new-1")))
            assertTrue(uploader.enqueue(currentGeneration, item("new-2")))

            val upload = uploads.poll(3, TimeUnit.SECONDS)
            assertNotNull(upload)
            assertEquals(2, upload!!.first)
            assertEquals(listOf("new-1", "new-2"), upload.second.items.map { it.msg_id })
            assertNull(uploads.poll(100, TimeUnit.MILLISECONDS))
        } finally {
            uploader.stop()
        }
        assertFalse(uploader.enqueue(currentGeneration, item("after-stop")))
    }

    private fun item(id: String) = DanmakuItem(
        msg_id = id,
        nickname = "测试用户",
        content = id,
        ts = 1733900000.125,
    )
}
