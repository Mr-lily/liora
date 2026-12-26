package dev.liora.preview

import org.junit.Assert.*
import org.junit.Test

class PoliciesTest {
    @Test fun clampsOverlayToAvailableArea() {
        assertEquals(0 to 45, OverlayGeometry.clamp(-1, 50, 100, 60, 12, 15))
    }
    @Test fun watchdogUsesBoundsAndDoesNotCountForwardMotion() {
        assertEquals(20_000L, PlaybackWatchdog.timeoutMsFor("好"))
        assertEquals(600_000L, PlaybackWatchdog.timeoutMsFor("文".repeat(9000)))
        assertTrue(PlaybackWatchdog.isStalled(5, 5, 10000))
        assertFalse(PlaybackWatchdog.isStalled(5, 6, 10000))
    }
    @Test fun recoveryDoesNotReplayFailuresRepeatedly() {
        val policy = PlayerRecovery()
        assertFalse(policy.beginIfNeeded(0))
        policy.failed(); assertTrue(policy.beginIfNeeded(0))
        policy.failed(); assertFalse(policy.beginIfNeeded(100))
        assertTrue(policy.beginIfNeeded(30_000))
        policy.completed(); assertFalse(policy.beginIfNeeded(100_000))
    }
}
