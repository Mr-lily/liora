package app.liora.selfhost.live

import app.liora.selfhost.data.AuthSnapshot
import org.junit.Assert.*
import org.junit.Test

class PlaybackInterruptionTest {
    private val now = 1700000000000L
    private val main = "test.package"
    private val mark = PlaybackCheckpoint("owner", 7, 123, now - 60_000)
    private val killed = PlaybackExit(main, mark.pid, now - 1000, true)
    private fun matches(vararg records: PlaybackExit, owner: String? = "owner", tasks: Set<Int> = setOf(7)) =
        PlaybackExitPolicy.matches(mark, owner, tasks, main, records.toList(), now)

    @Test fun recentUserRequestedExitOfAttachedMainProcessMatches() {
        assertTrue(matches(killed, killed.copy(process = "$main:helper", time = now, userRequested = false)))
        assertEquals(mark, PlaybackCheckpoint.decode(mark.encode()))
    }

    @Test fun ignoreMissingDamagedOrWrongProcessEvidence() {
        assertNull(PlaybackCheckpoint.decode(null))
        assertNull(PlaybackCheckpoint.decode("owner:7:-1:1000"))
        assertNull(PlaybackCheckpoint.decode("owner:other:123:1000"))
        assertFalse(matches())
        assertFalse(matches(killed.copy(process = "$main:helper")))
        assertFalse(matches(killed.copy(pid = 124)))
    }

    @Test fun doNotFindAnOlderForceStopBehindANewerMainProcessDeath() {
        assertFalse(matches(killed, killed.copy(time = now, userRequested = false)))
        assertFalse(matches(killed.copy(userRequested = false)))
    }

    @Test fun oldFutureOrPreAttachmentExitCannotTriggerNotice() {
        assertFalse(matches(killed.copy(time = mark.attachedAt - 1)))
        assertFalse(matches(killed.copy(time = now + 1)))
        val oldMark = mark.copy(attachedAt = now - 48 * 3_600_000L)
        assertFalse(PlaybackExitPolicy.matches(oldMark, "owner", setOf(7), main,
            listOf(killed.copy(time = now - 25 * 3_600_000L)), now))
    }

    @Test fun rejectWrongAccountOrTaskNoLongerReportedActive() {
        assertFalse(matches(killed, owner = null))
        assertFalse(matches(killed, owner = "another account"))
        assertFalse(matches(killed, tasks = emptySet()))
        assertFalse(matches(killed, tasks = setOf(9)))
    }

    @Test fun cleanDetachAndLateOldCallbacksCannotGenerateOrConsumeANewerNotice() {
        var disk: String? = null
        fun ledger() = PlaybackCheckpointLedger({ disk }, { disk = it })
        val oldProcess = ledger()
        val key = SessionKey(1, 1, mark.taskId)
        oldProcess.attach(key, mark)
        oldProcess.close(key)
        assertNull(ledger().peek()) // Explicit end, detach and identity cleanup use this path.
        oldProcess.attach(key, mark)
        val reopened = ledger()
        assertEquals(mark, reopened.peek()) // Previous process died without closing its local session.
        val second = mark.copy(taskId = 8, attachedAt = now)
        val secondKey = SessionKey(1, 2, second.taskId)
        reopened.attach(secondKey, second)
        oldProcess.close(key)
        assertFalse(reopened.claim(mark))
        assertEquals(second, reopened.peek())
        assertTrue(reopened.claim(second))
        assertFalse(ledger().claim(second))
    }

    @Test fun sameServerAccountCanReopenAfterSigningInAgainButCannotCrossAccountOrServer() {
        val first = PlaybackExitPolicy.owner(AuthSnapshot(4, "https://a.test/v1/", "first", "100"))
        val again = PlaybackExitPolicy.owner(AuthSnapshot(5, "https://a.test/v1/", "second", "100"))
        assertNotNull(first)
        assertEquals(first, again)
        assertNotEquals(first, PlaybackExitPolicy.owner(AuthSnapshot(4, "https://b.test/v1/", "first", "100")))
        assertNotEquals(first, PlaybackExitPolicy.owner(AuthSnapshot(4, "https://a.test/v1/", "first", "200")))
        assertNull(PlaybackExitPolicy.owner(AuthSnapshot(4, "https://a.test/v1/", null, "100")))
        assertNull(PlaybackExitPolicy.owner(AuthSnapshot(4, "https://a.test/v1/", "first", null)))
    }
}
