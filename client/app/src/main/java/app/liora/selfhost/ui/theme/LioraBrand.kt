package app.liora.selfhost.ui.theme

import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.size
import androidx.compose.ui.res.painterResource
import app.liora.selfhost.R
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.graphics.vector.PathParser
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp

/** V2.1 线性图标，路径与设计稿 `Liora-Android-V2.1.html` 的 icons 表一致。 */
object LioraIcons {
    private fun stroke(name: String, pathData: String): ImageVector =
        ImageVector.Builder(
            name = name,
            defaultWidth = 24.dp,
            defaultHeight = 24.dp,
            viewportWidth = 24f,
            viewportHeight = 24f,
        ).apply {
            addPath(
                pathData = PathParser().parsePathString(pathData).toNodes(),
                fill = null,
                stroke = SolidColor(Color.Black),
                strokeLineWidth = 1.85f,
                strokeLineCap = StrokeCap.Round,
                strokeLineJoin = StrokeJoin.Round,
            )
        }.build()

    val Version: ImageVector by lazy { stroke("Version", "M12 16V3m-5 5 5-5 5 5M4 15v5h16v-5") }
    val Wave: ImageVector by lazy { stroke("Wave", "M3 10v4m4-8v12m5-15v18m5-14v10m4-8v6") }
    val Home: ImageVector by lazy { stroke("Home", "M3 10l9-7 9 7v10a1 1 0 0 1-1 1h-5v-7H9v7H4a1 1 0 0 1-1-1z") }
    val Book: ImageVector by lazy { stroke("Book", "M12 6Q8 3 2 5v15q5-2 10 0 5-2 10 0V5q-6-2-10 1v14") }
    val Time: ImageVector by lazy { stroke("Time", "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0M12 7v5l4 2") }
    val Me: ImageVector by lazy { stroke("Me", "M16 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0M4 21a8 7 0 0 1 16 0") }
    val Next: ImageVector by lazy { stroke("Next", "M9 6l6 6-6 6") }
    val Back: ImageVector by lazy { stroke("Back", "M19 12H5m7-7-7 7 7 7") }
    val Swap: ImageVector by lazy { stroke("Swap", "M4 8h16l-4-4m4 12H4l4 4") }
    val Mic: ImageVector by lazy { stroke("Mic", "M9 6a3 3 0 0 1 6 0v6a3 3 0 0 1-6 0zM5 11v1a7 7 0 0 0 14 0v-1m-7 8v3") }
    val Msg: ImageVector by lazy { stroke("Msg", "M21 11a9 8.5 0 0 1-13 8l-5 1 1-5a9 8.5 0 1 1 17-4M8 11h.1m4 0h.1m4 0h.1") }
    val Close: ImageVector by lazy { stroke("Close", "M6 6l12 12M6 18 18 6") }
    val Arrow: ImageVector by lazy { stroke("Arrow", "M4 12h16m-7-7 7 7-7 7") }
    val Minus: ImageVector by lazy { stroke("Minus", "M5 12h14") }
    val Pause: ImageVector by lazy { stroke("Pause", "M9 6v12m6-12v12") }
    val Play: ImageVector by lazy { stroke("Play", "M7 4l12 8-12 8z") }
    val Check: ImageVector by lazy { stroke("Check", "M4 12l5 5L20 6") }
    val Plus: ImageVector by lazy { stroke("Plus", "M4 12h16M12 4v16") }
    val Shield: ImageVector by lazy { stroke("Shield", "M12 2l8 3v6q0 7-8 11-8-4-8-11V5zM8 11l3 3 5-5") }
    val Room: ImageVector by lazy { stroke("Room", "M18 5a10 10 0 0 1 0 14M6 5a10 10 0 0 0 0 14M15 8a5 5 0 0 1 0 8M9 8a5 5 0 0 0 0 8M12 12h.1") }
    val More: ImageVector by lazy { stroke("More", "M5 12h.1m6.9 0h.1m6.9 0h.1") }
}

/** 潮声标志，日夜颜色由资源限定符切换。 */
@Composable
fun BrandMark(modifier: Modifier = Modifier, size: Dp = 30.dp) {
    Image(painterResource(R.drawable.ic_liora_mark), contentDescription = null, modifier = modifier.size(size))
}
