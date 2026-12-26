package app.liora.selfhost.floating

import app.liora.selfhost.live.LiveSession
import app.liora.selfhost.live.SessionKey
import app.liora.selfhost.live.SessionPhase

internal enum class OverlayOpenDecision { START, NEED_PERMISSION, IGNORE, FAILED }

internal fun canShowSessionOverlay(session: LiveSession, key: SessionKey): Boolean =
    session.key == key && session.playerReady &&
        (session.phase == SessionPhase.CONNECTING || session.phase == SessionPhase.LIVE || session.phase == SessionPhase.PAUSED)

/** 一次显式开播只自动尝试一次；授权返回或手点可补开同一活跃会话。 */
internal class OverlayLaunchGate {
    private var autoAttempted: SessionKey? = null
    private var pending: SessionKey? = null

    @Synchronized
    fun request(
        session: LiveSession,
        key: SessionKey,
        automatic: Boolean,
        permissionAllowed: Boolean,
    ): OverlayOpenDecision {
        if (!canShowSessionOverlay(session, key)) return OverlayOpenDecision.IGNORE
        if (automatic) {
            if (autoAttempted == key) return OverlayOpenDecision.IGNORE
            autoAttempted = key
        }
        if (session.overlayVisible || pending == key) return OverlayOpenDecision.IGNORE
        if (!permissionAllowed) return OverlayOpenDecision.NEED_PERMISSION
        pending = key
        return OverlayOpenDecision.START
    }

    /** 接受对应会话一次发出的服务请求。旧命令、重复命令不挂窗。 */
    @Synchronized
    fun takePending(key: SessionKey): Boolean {
        if (pending != key) return false
        pending = null
        return true
    }
}
