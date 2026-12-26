package app.liora.selfhost.live

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class CollectorPresentationTest {
    private fun snapshot(
        source: String? = "authorized_push",
        configuredRunning: Boolean? = true,
        alive: Boolean? = null,
        localMounted: Boolean? = true,
        localFinished: Boolean = false,
        localError: String? = null,
        liveEnded: Boolean? = null,
        lastFrameAgoMs: Long? = 1_000,
        busy: Boolean = false,
    ) = CollectorSnapshot(
        configuredSource = source,
        configuredRunning = configuredRunning,
        remoteKind = source,
        remoteRunning = configuredRunning,
        alive = alive,
        reconnects = 0,
        liveEnded = liveEnded,
        lastFrameAgoMs = lastFrameAgoMs,
        localMounted = localMounted,
        localFinished = localFinished,
        localError = localError,
        actionBusy = busy,
    )

    @Test
    fun `manual and empty source never present as real collecting`() {
        assertTrue(CollectorPresentationPolicy.present(snapshot(source = "manual")) is CollectorPresentation.Manual)
        assertTrue(CollectorPresentationPolicy.present(snapshot(source = "")) is CollectorPresentation.Manual)
        assertTrue(CollectorPresentationPolicy.present(snapshot(source = "android_manual")) is CollectorPresentation.Manual)
    }

    @Test
    fun `not configured real source is not misleading as collecting`() {
        val p = CollectorPresentationPolicy.present(snapshot(configuredRunning = false, localMounted = null))
        assertTrue(p is CollectorPresentation.NotCollecting)
        assertFalse(p.canRetry)
    }

    @Test
    fun `alive false alone is not taken as browser gone and gives no retry`() {
        val p = CollectorPresentationPolicy.present(snapshot(alive = false, localMounted = null))
        assertTrue(p is CollectorPresentation.Running)
        assertFalse(p.canRetry)
        assertEquals("采集中", p.text)
    }

    @Test
    fun `explicit unmounted with alive false offers retry`() {
        val p = CollectorPresentationPolicy.present(snapshot(alive = false, localMounted = false))
        assertTrue(p is CollectorPresentation.Retry)
        assertTrue(p.canRetry)
    }

    @Test
    fun `live ended and local finished show ended`() {
        assertTrue(CollectorPresentationPolicy.present(snapshot(liveEnded = true)) is CollectorPresentation.Ended)
        assertTrue(CollectorPresentationPolicy.present(snapshot(localFinished = true)) is CollectorPresentation.Ended)
    }

    @Test
    fun `busy action shows starting`() {
        assertTrue(CollectorPresentationPolicy.present(snapshot(busy = true)) is CollectorPresentation.Starting)
    }

    @Test
    fun `missing first frame waits and long gap becomes timeout`() {
        assertTrue(CollectorPresentationPolicy.present(snapshot(lastFrameAgoMs = null)) is CollectorPresentation.WaitingFirstFrame)
        val timeout = CollectorPresentationPolicy.present(snapshot(lastFrameAgoMs = 60_000))
        assertTrue(timeout is CollectorPresentation.NoFrameTimeout)
        assertFalse(timeout.canRetry)

        val localGone = CollectorPresentationPolicy.present(snapshot(lastFrameAgoMs = 60_000, localMounted = false))
        assertTrue(localGone is CollectorPresentation.Retry)
        assertTrue(localGone.canRetry)
    }

    @Test
    fun `local error is mapped to fixed Chinese and never leaks raw exception or url`() {
        val raw = "java.lang.RuntimeException: timeouterror http://127.0.0.1:9222 at Foo.bar(Foo.kt:1)"
        val mapped = CollectorErrorText.map(raw)
        assertTrue(mapped.contains("超时"))
        assertFalse(mapped.contains("RuntimeException"))
        assertFalse(mapped.contains("http"))
        assertEquals("采集失败，可点击重试", CollectorErrorText.map(""))
        assertFalse(CollectorErrorText.scrubForLog(raw).contains("Foo.kt"))
    }
}