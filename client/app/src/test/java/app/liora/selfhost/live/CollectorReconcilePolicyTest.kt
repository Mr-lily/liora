package app.liora.selfhost.live

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class CollectorReconcilePolicyTest {
    @Test
    fun inheritedSourceStartsCollectorOnlyWhenServerConfirmsWait() {
        assertEquals("", CollectorReconcilePolicy.resolveSource(" ", null, waitingForLive = true))
        assertEquals("", CollectorReconcilePolicy.resolveSource("", null, waitingForLive = false))
        assertEquals("manual", CollectorReconcilePolicy.resolveSource("manual", null, waitingForLive = true))
        assertEquals("android_manual", CollectorReconcilePolicy.resolveSource("android_manual", null, waitingForLive = true))
        assertEquals("authorized_push", CollectorReconcilePolicy.resolveSource("", "authorized_push"))
    }

    @Test
    fun `connecting source switch is not marked ensured until connected`() {
        assertFalse(CollectorReconcilePolicy.shouldMarkEnsuredSource(SessionPhase.CONNECTING, "authorized_push"))
        assertTrue(CollectorReconcilePolicy.shouldMarkEnsuredSource(SessionPhase.LIVE, "authorized_push"))
        assertTrue(CollectorReconcilePolicy.shouldMarkEnsuredSource(SessionPhase.PAUSED, "authorized_push"))
        assertFalse(CollectorReconcilePolicy.shouldMarkEnsuredSource(SessionPhase.LIVE, "manual"))
        assertFalse(CollectorReconcilePolicy.shouldMarkEnsuredSource(SessionPhase.LIVE, ""))
    }

    @Test
    fun `forced retry starts even when local state says collector already started`() {
        assertFalse(CollectorReconcilePolicy.shouldStartCollector(true, startRequested = true, forceStart = false))
        assertTrue(CollectorReconcilePolicy.shouldStartCollector(true, startRequested = true, forceStart = true))
        assertTrue(CollectorReconcilePolicy.shouldStartCollector(true, startRequested = false, forceStart = false))
        assertFalse(CollectorReconcilePolicy.shouldStartCollector(false, startRequested = false, forceStart = true))
    }

    @Test
    fun `manual source still issues stop when previous stop request failed`() {
        assertTrue(CollectorReconcilePolicy.shouldStopCollector(false, startRequested = true, stopUnconfirmed = false))
        assertTrue(CollectorReconcilePolicy.shouldStopCollector(false, startRequested = false, stopUnconfirmed = true))
        assertTrue(CollectorReconcilePolicy.shouldStopCollector(false, startRequested = true, stopUnconfirmed = true))
        assertFalse(CollectorReconcilePolicy.shouldStopCollector(false, startRequested = false, stopUnconfirmed = false))
        assertFalse(CollectorReconcilePolicy.shouldStopCollector(true, startRequested = true, stopUnconfirmed = true))
    }
}