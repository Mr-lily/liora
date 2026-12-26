package app.liora.selfhost.ui.screen

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ScriptDetailLayoutTest {
    @Test
    fun `regular portrait keeps both import actions above the system bars`() {
        assertTrue(ScriptDetailLayout.pinChrome(780f, 1f))
        assertTrue(ScriptDetailLayout.pinChrome(640f, 1.3f))
    }

    @Test
    fun `short window and keyboard move actions into the same scroll surface`() {
        assertFalse(ScriptDetailLayout.pinChrome(300f, 1f))
        assertFalse(ScriptDetailLayout.pinChrome(236f, 1.3f))
    }

    @Test
    fun `very large text scrolls even when the window is normally tall`() {
        assertFalse(ScriptDetailLayout.pinChrome(640f, 2f))
        assertTrue(ScriptDetailLayout.pinChrome(800f, 2f))
    }
}
