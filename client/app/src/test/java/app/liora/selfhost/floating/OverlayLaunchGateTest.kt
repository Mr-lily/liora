package app.liora.selfhost.floating

import app.liora.selfhost.live.LiveSession
import app.liora.selfhost.live.SessionKey
import app.liora.selfhost.live.SessionPhase
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class OverlayLaunchGateTest {
    private val first = SessionKey(identityEpoch = 2, epoch = 7, taskId = 23)

    private fun attached(key: SessionKey = first, phase: SessionPhase = SessionPhase.CONNECTING) =
        LiveSession(key = key, taskId = key.taskId, phase = phase, playerReady = true)

    @Test fun onlyAttachedCurrentSessionCanOpen() {
        val gate = OverlayLaunchGate()
        assertEquals(OverlayOpenDecision.IGNORE, gate.request(LiveSession(), first, true, true))
        assertEquals(OverlayOpenDecision.IGNORE, gate.request(attached().copy(playerReady = false), first, true, true))
        assertEquals(OverlayOpenDecision.IGNORE, gate.request(attached(phase = SessionPhase.STOPPED), first, true, true))
        assertFalse(gate.takePending(first))
        assertEquals(OverlayOpenDecision.START, gate.request(attached(), first, true, true))
    }

    @Test fun anAutomaticStartIsConsumedOnceAndManualReopenRemainsAvailable() {
        val gate = OverlayLaunchGate()
        assertEquals(OverlayOpenDecision.START, gate.request(attached(), first, true, true))
        assertEquals(OverlayOpenDecision.IGNORE, gate.request(attached(), first, false, true))
        assertTrue(gate.takePending(first))
        assertFalse(gate.takePending(first))
        // After user closes the window, a reconnect/resume/duplicate automatic action must not reopen it.
        val live = attached(phase = SessionPhase.LIVE)
        val paused = attached(phase = SessionPhase.PAUSED)
        assertEquals(OverlayOpenDecision.IGNORE, gate.request(live, first, true, true))
        assertEquals(OverlayOpenDecision.IGNORE, gate.request(paused, first, true, true))
        assertEquals(OverlayOpenDecision.START, gate.request(live, first, false, true))
    }

    @Test fun permissionFailureDoesNotScheduleADeferredAutomaticWindow() {
        val gate = OverlayLaunchGate()
        val live = attached(phase = SessionPhase.LIVE)
        assertEquals(OverlayOpenDecision.NEED_PERMISSION, gate.request(live, first, true, false))
        assertFalse(gate.takePending(first))
        assertEquals(OverlayOpenDecision.IGNORE, gate.request(live, first, true, true))
        assertEquals(OverlayOpenDecision.START, gate.request(live, first, false, true))
    }

    @Test fun delayedPermissionResultOrServiceStartCannotTouchReplacementOrStoppedSession() {
        val gate = OverlayLaunchGate()
        val sameTaskNewRun = first.copy(epoch = 8)
        val otherIdentity = first.copy(identityEpoch = 3, epoch = 8)
        assertFalse(canShowSessionOverlay(attached(sameTaskNewRun), first))
        assertFalse(canShowSessionOverlay(attached(otherIdentity), first))
        assertFalse(canShowSessionOverlay(attached(phase = SessionPhase.STOPPED), first))
        assertEquals(OverlayOpenDecision.IGNORE, gate.request(attached(sameTaskNewRun), first, false, true))

        assertEquals(OverlayOpenDecision.START, gate.request(attached(), first, true, true))
        assertEquals(OverlayOpenDecision.START, gate.request(attached(sameTaskNewRun), sameTaskNewRun, true, true))
        assertFalse(gate.takePending(first))
        assertTrue(gate.takePending(sameTaskNewRun))
    }

    @Test fun systemRefusalCanBeRetriedManuallyWithoutRepeatingAutomaticRequest() {
        val gate = OverlayLaunchGate()
        assertEquals(OverlayOpenDecision.START, gate.request(attached(), first, true, true))
        assertTrue(gate.takePending(first)) // release when Context.startService fails
        assertEquals(OverlayOpenDecision.IGNORE, gate.request(attached(), first, true, true))
        assertEquals(OverlayOpenDecision.START, gate.request(attached(), first, false, true))
    }
}
