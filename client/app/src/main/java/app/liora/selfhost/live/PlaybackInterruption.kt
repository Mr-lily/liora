package app.liora.selfhost.live

import android.app.ActivityManager
import android.app.ApplicationExitInfo
import android.content.Context
import android.os.Build
import android.os.Process
import app.liora.selfhost.data.AuthSnapshot
import app.liora.selfhost.data.UserPrefs
import dagger.hilt.android.qualifiers.ApplicationContext
import java.security.MessageDigest
import javax.inject.Inject
import javax.inject.Singleton
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/** Local hint only. It must never start a player, reconnect a task, or change server state. */
internal data class PlaybackCheckpoint(val owner: String, val taskId: Int, val pid: Int, val attachedAt: Long) {
    fun encode() = "$owner:$taskId:$pid:$attachedAt"

    companion object {
        fun decode(raw: String?): PlaybackCheckpoint? {
            val p = raw?.split(':') ?: return null
            if (p.size != 4 || p[0].isBlank()) return null
            return PlaybackCheckpoint(p[0], p[1].toIntOrNull() ?: return null,
                p[2].toIntOrNull() ?: return null, p[3].toLongOrNull() ?: return null)
                .takeIf { it.taskId > 0 && it.pid > 0 && it.attachedAt > 0 }
        }
    }
}

internal data class PlaybackExit(val process: String, val pid: Int, val time: Long, val userRequested: Boolean)

internal object PlaybackExitPolicy {
    fun owner(identity: AuthSnapshot): String? {
        if (identity.token.isNullOrBlank()) return null
        val phone = identity.phone?.trim()?.takeIf { it.isNotEmpty() } ?: return null
        // An opaque local scope, stable across same-account sign-in. Never store the phone, address or token in the marker.
        return MessageDigest.getInstance("SHA-256")
            .digest((identity.root + '\u0000' + phone).toByteArray(Charsets.UTF_8))
            .joinToString("") { "%02x".format(it) }
    }

    fun matches(mark: PlaybackCheckpoint, owner: String?, runningTaskIds: Set<Int>, mainProcess: String,
                exits: List<PlaybackExit>, now: Long): Boolean {
        if (mark.owner != owner || mark.taskId !in runningTaskIds) return false
        // Inspect the latest *main-process* exit, never hunt back through older records for a desired reason.
        val last = exits.filter { it.process == mainProcess }.maxByOrNull { it.time } ?: return false
        return last.userRequested && last.pid == mark.pid && last.time >= mark.attachedAt &&
            last.time in (now - 24 * 60 * 60_000L)..now
    }
}

/** A matching normal detach cancels the hint; a history read arriving late can consume only its own marker. */
internal class PlaybackCheckpointLedger(private val read: () -> String?, private val write: (String?) -> Unit) {
    private var current: Pair<SessionKey, PlaybackCheckpoint>? = null

    @Synchronized fun attach(key: SessionKey, mark: PlaybackCheckpoint) {
        write(mark.encode())
        current = key to mark
    }

    @Synchronized fun peek() = PlaybackCheckpoint.decode(read())

    @Synchronized fun claim(mark: PlaybackCheckpoint): Boolean {
        if (read() != mark.encode()) return false
        write(null)
        return true
    }

    @Synchronized fun close(key: SessionKey) {
        val (activeKey, mark) = current ?: return
        if (activeKey != key) return
        claim(mark)
        current = null
    }
}

@Singleton
class PlaybackInterruption @Inject constructor(
    @ApplicationContext private val context: Context,
    private val prefs: UserPrefs,
) {
    internal fun rememberAttached(key: SessionKey, identity: AuthSnapshot) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) return
        val owner = PlaybackExitPolicy.owner(identity) ?: return
        val mark = PlaybackCheckpoint(owner, key.taskId, Process.myPid(), System.currentTimeMillis())
        prefs.playbackMarkers.attach(key, mark)
    }

    internal fun forgetClosed(key: SessionKey) = prefs.playbackMarkers.close(key)

    internal suspend fun previous(identity: AuthSnapshot, runningTaskIds: Set<Int>): PlaybackCheckpoint? =
        withContext(Dispatchers.IO) {
            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R || runningTaskIds.isEmpty()) return@withContext null
            val mark = prefs.playbackMarkers.peek() ?: return@withContext null
            val owner = PlaybackExitPolicy.owner(identity)
            if (mark.owner != owner || mark.taskId !in runningTaskIds) return@withContext null
            val manager = context.getSystemService(ActivityManager::class.java) ?: return@withContext null
            val history = try {
                manager.getHistoricalProcessExitReasons(context.packageName, 0, 8).map {
                    PlaybackExit(it.processName, it.pid, it.timestamp, it.reason == ApplicationExitInfo.REASON_USER_REQUESTED)
                }
            } catch (_: RuntimeException) {
                // Optional OEM diagnostic: failure must not delay or disable manual attach.
                return@withContext null
            }
            mark.takeIf { PlaybackExitPolicy.matches(it, owner, runningTaskIds,
                context.applicationInfo.processName, history, System.currentTimeMillis()) }
        }

    /** Compare-and-remove: a late history read must not consume a newer attachment. */
    internal fun claim(mark: PlaybackCheckpoint): Boolean = prefs.playbackMarkers.claim(mark)
}
