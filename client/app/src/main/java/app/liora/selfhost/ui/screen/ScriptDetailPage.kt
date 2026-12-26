package app.liora.selfhost.ui.screen

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.dp

internal object ScriptDetailLayout {
    // Leave enough height for both actions and some preview. A short window (incl.
    // IME and split-size windows) must be able to scroll the header and actions too.
    fun pinChrome(availableHeightDp: Float, fontScale: Float): Boolean =
        availableHeightDp >= 400f * fontScale.coerceAtLeast(1f)
}

/** Full-window import and rewrite share one inset owner and one scroll surface. */
@Composable
internal fun ScriptDetailPage(
    header: @Composable () -> Unit,
    actions: @Composable () -> Unit,
    state: LazyListState = rememberLazyListState(),
    content: LazyListScope.() -> Unit,
) {
    Surface(Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) {
        // Main activity is edge-to-edge with adjustResize. safeDrawing includes the
        // keyboard, cutout and system bars; already-consumed insets aren't added twice.
        BoxWithConstraints(Modifier.fillMaxSize().safeDrawingPadding()) {
            val gutter = if (maxWidth < 350.dp) 16.dp else 22.dp
            val pinned = ScriptDetailLayout.pinChrome(maxHeight.value, LocalDensity.current.fontScale)
            Column(Modifier.fillMaxSize().padding(horizontal = gutter)) {
                if (pinned) header()
                LazyColumn(
                    Modifier.weight(1f).fillMaxWidth(),
                    state = state,
                    contentPadding = PaddingValues(vertical = 12.dp),
                    verticalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    if (!pinned) item(key = "script-detail-header") { header() }
                    content()
                    if (!pinned) item(key = "script-detail-actions") { ScriptDetailActions(actions) }
                }
                if (pinned) ScriptDetailActions(actions)
            }
        }
    }
}

@Composable
private fun ScriptDetailActions(content: @Composable () -> Unit) {
    Column(
        Modifier.fillMaxWidth().padding(vertical = 8.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        content()
    }
}
