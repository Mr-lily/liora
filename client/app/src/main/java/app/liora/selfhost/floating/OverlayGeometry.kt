package app.liora.selfhost.floating

import kotlin.math.roundToInt

/** 悬浮窗坐标边界：球与面板拖动后始终至少完整留在屏幕内。 */
object OverlayGeometry {
    fun clamp(x: Int, y: Int, screenW: Int, screenH: Int, viewW: Int, viewH: Int): Pair<Int, Int> {
        if (screenW <= 0 || screenH <= 0) return x to y
        val maxX = (screenW - viewW).coerceAtLeast(0)
        val maxY = (screenH - viewH).coerceAtLeast(0)
        return x.coerceIn(0, maxX) to y.coerceIn(0, maxY)
    }

    /** 按移动增量更新并夹取；拖动期间屏幕旋转后按最新尺寸重新收敛。 */
    fun dragTo(
        startX: Int,
        startY: Int,
        dx: Int,
        dy: Int,
        screenW: Int,
        screenH: Int,
        viewW: Int,
        viewH: Int,
    ): Pair<Int, Int> = clamp(startX + dx, startY + dy, screenW, screenH, viewW, viewH)

    fun panelAnchor(
        ballX: Int,
        ballY: Int,
        ballW: Int,
        ballH: Int,
        panelW: Int,
        panelH: Int,
        screenW: Int,
        screenH: Int,
    ): Pair<Int, Int> {
        val gap = 12
        val preferRight = ballX + ballW + gap + panelW <= screenW
        val rawX = if (preferRight) ballX + ballW + gap else ballX - panelW - gap
        val rawY = if (ballY + panelH <= screenH) ballY else ballY + ballH - panelH
        return clamp(rawX, rawY, screenW, screenH, panelW, panelH)
    }
}