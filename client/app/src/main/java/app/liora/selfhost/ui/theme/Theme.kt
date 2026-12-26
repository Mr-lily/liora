package app.liora.selfhost.ui.theme

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Shapes
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

private val LightColors = lightColorScheme(
    primary = Color(0xFF086864),
    onPrimary = Color.White,
    primaryContainer = Color(0xFFE1F1F7),
    onPrimaryContainer = Color(0xFF162F40),
    secondary = Color(0xFF536B77),
    onSecondary = Color.White,
    secondaryContainer = Color(0xFFE1F1F7),
    onSecondaryContainer = Color(0xFF162F40),
    tertiary = Color(0xFF2E7F7A),
    onTertiary = Color.White,
    tertiaryContainer = Color(0xFFA5DEDA),
    onTertiaryContainer = Color(0xFF162F40),
    background = Color(0xFFFCFBF7),
    onBackground = Color(0xFF162F40),
    surface = Color(0xFFFFFDF8),
    onSurface = Color(0xFF162F40),
    surfaceVariant = Color(0xFFEAF0EF),
    onSurfaceVariant = Color(0xFF536B77),
    surfaceTint = Color(0xFF086864),
    surfaceBright = Color(0xFFFFFDF8),
    surfaceDim = Color(0xFFECE7DD),
    surfaceContainerLowest = Color(0xFFFFFDF8),
    surfaceContainerLow = Color(0xFFFCFBF7),
    surfaceContainer = Color(0xFFFAF6EE),
    surfaceContainerHigh = Color(0xFFF5F1E8),
    surfaceContainerHighest = Color(0xFFEFEAE0),
    outline = Color(0xFFA3B4B8),
    outlineVariant = Color(0xFFE8E3D8),
    error = Color(0xFFAE4132),
    errorContainer = Color(0xFFFFE9E4),
    onErrorContainer = Color(0xFF7A2A1E),
)

private val DarkColors = darkColorScheme(
    primary = Color(0xFF98DFD5),
    onPrimary = Color(0xFF103432),
    primaryContainer = Color(0xFF235955),
    onPrimaryContainer = Color(0xFFF4F8F6),
    secondary = Color(0xFFB7CDD0),
    onSecondary = Color(0xFF162F40),
    secondaryContainer = Color(0xFF203F50),
    onSecondaryContainer = Color(0xFFF4F8F6),
    tertiary = Color(0xFFFFD6B1),
    onTertiary = Color(0xFF4A2A12),
    tertiaryContainer = Color(0xFF845B47),
    onTertiaryContainer = Color(0xFFFFF1E5),
    background = Color(0xFF10242C),
    onBackground = Color(0xFFF4F8F6),
    surface = Color(0xFF18343B),
    onSurface = Color(0xFFF4F8F6),
    surfaceVariant = Color(0xFF203F50),
    onSurfaceVariant = Color(0xFFB7CDD0),
    surfaceTint = Color(0xFF98DFD5),
    surfaceBright = Color(0xFF264A57),
    surfaceDim = Color(0xFF0C1D24),
    surfaceContainerLowest = Color(0xFF0C1D24),
    surfaceContainerLow = Color(0xFF142C35),
    surfaceContainer = Color(0xFF18343B),
    surfaceContainerHigh = Color(0xFF203F50),
    surfaceContainerHighest = Color(0xFF264A57),
    outline = Color(0xFF4E6A72),
    outlineVariant = Color(0xFF2C4A52),
    error = Color(0xFFFFB4A5),
    errorContainer = Color(0xFF7A2A1E),
    onErrorContainer = Color(0xFFFFDAD3),
)

private val AppTypography = Typography(
    headlineSmall = TextStyle(fontSize = 28.sp, lineHeight = 36.sp, fontWeight = FontWeight.Bold, letterSpacing = (-0.6).sp),
    titleLarge = TextStyle(fontSize = 21.sp, lineHeight = 30.sp, fontWeight = FontWeight.Bold, letterSpacing = (-0.2).sp),
    titleMedium = TextStyle(fontSize = 17.sp, lineHeight = 24.sp, fontWeight = FontWeight.SemiBold),
    titleSmall = TextStyle(fontSize = 15.sp, lineHeight = 22.sp, fontWeight = FontWeight.SemiBold),
    bodyLarge = TextStyle(fontSize = 16.sp, lineHeight = 25.sp),
    bodyMedium = TextStyle(fontSize = 14.sp, lineHeight = 22.sp),
    labelLarge = TextStyle(fontSize = 15.sp, lineHeight = 20.sp, fontWeight = FontWeight.SemiBold),
    labelMedium = TextStyle(fontSize = 12.sp, lineHeight = 17.sp, fontWeight = FontWeight.Medium),
)

private val AppShapes = Shapes(
    small = RoundedCornerShape(12.dp),
    medium = RoundedCornerShape(20.dp),
    large = RoundedCornerShape(26.dp),
)

/** 潮汐 V2.1 专用字号层级，不改变旧页面沿用的 Material 全局字号。 */
object LioraType {
    val taskTitle: TextStyle
        @Composable get() = TextStyle(
            fontSize = 28.sp,
            lineHeight = 40.sp,
            fontWeight = FontWeight.Bold,
            color = MaterialTheme.colorScheme.onSurface,
        )

    val floatingTitle: TextStyle
        @Composable get() = TextStyle(
            fontSize = 20.sp,
            lineHeight = 28.sp,
            fontWeight = FontWeight.Bold,
            color = MaterialTheme.colorScheme.onSurface,
        )

    val script: TextStyle
        @Composable get() = TextStyle(
            fontSize = 19.sp,
            lineHeight = 28.sp,
            color = MaterialTheme.colorScheme.onSurface,
        )

    val body: TextStyle
        @Composable get() = TextStyle(
            fontSize = 16.sp,
            lineHeight = 24.sp,
            color = MaterialTheme.colorScheme.onSurface,
        )

    val caption: TextStyle
        @Composable get() = TextStyle(
            fontSize = 14.sp,
            lineHeight = 21.sp,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )

    val pageTitle: TextStyle
        @Composable get() = TextStyle(
            fontSize = 26.sp,
            lineHeight = 34.sp,
            fontWeight = FontWeight.Bold,
            letterSpacing = (-0.8).sp,
            color = MaterialTheme.colorScheme.onSurface,
        )

    val brand: TextStyle
        @Composable get() = TextStyle(
            fontSize = 27.sp,
            lineHeight = 34.sp,
            fontWeight = FontWeight.Bold,
            letterSpacing = (-0.8).sp,
            color = MaterialTheme.colorScheme.onSurface,
        )

    val kicker: TextStyle
        @Composable get() = TextStyle(
            fontSize = 15.sp,
            lineHeight = 22.sp,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )

    val button: TextStyle
        @Composable get() = TextStyle(
            fontSize = 17.sp,
            lineHeight = 24.sp,
            fontWeight = FontWeight.SemiBold,
        )

    val meta: TextStyle
        @Composable get() = TextStyle(
            fontSize = 15.sp,
            lineHeight = 22.sp,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
}

/** 日间潮汐色板，用于品牌插画与需要精确还原设计稿的局部。 */
object LioraPalette {
    val Canvas = Color(0xFFFCFBF7)
    val Surface = Color(0xFFFFFDF8)
    val Ink = Color(0xFF162F40)
    val Muted = Color(0xFF536B77)
    val Teal = Color(0xFF086864)
    val TealDeep = Color(0xFF095C65)
    val TealInk = Color(0xFF075F60)
    val RowIcon = Color(0xFF417176)
    val Soft = Color(0xFFE4EFED)
    val SoftInk = Color(0xFF18575B)
    val Mist = Color(0xFFE1F1F7)
    val Aqua = Color(0xFFA5DEDA)
    val Apricot = Color(0xFFFFD6B1)
    val Danger = Color(0xFFAE4132)
    val Divider = Color(0xFFE8E3D8)
    val NavIdle = Color(0xFF586B76)
    val NavActive = Color(0xFF006D68)
}

@Composable
fun AiliveTheme(darkTheme: Boolean = isSystemInDarkTheme(), content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = if (darkTheme) DarkColors else LightColors,
        typography = AppTypography,
        shapes = AppShapes,
        content = content,
    )
}
