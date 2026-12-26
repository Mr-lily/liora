package app.liora.selfhost.ui.screen

import app.liora.selfhost.network.RoomPreview
import org.junit.Assert.*
import org.junit.Test

class RoomPreviewPolicyTest {
    @Test fun neverSavesDuringPreviewAndNamesAreOptional() {
        val form = CreateDraft(mode = RoomMode.NEW).editRoomInput("123456")
        assertTrue(form.canSaveRoom)
        assertNull(form.selectedRoomId)
        assertEquals(SubmitStage.Idle, form.stage)
        val noNames = form.applyRoomPreview(form.roomInputRevision, null)
        assertTrue(noNames.canSaveRoom)
        assertNull(noNames.roomPreviewId)
        assertNull(noNames.selectedRoomId)
        assertEquals("", noNames.roomTitle)
        assertEquals(SubmitStage.Saving, noNames.requestSave()!!.stage)
    }

    @Test fun manualValueAndIntentionalClearBeatDelayedResponse() {
        val f = CreateDraft(mode = RoomMode.NEW).editRoomInput("123456")
        val manual = f.editRoomTitle("我的自定义名").editRoomAnchor("")
        val result = manual.applyRoomPreview(f.roomInputRevision, RoomPreview("123456", "自动标题", "自动主播"))
        assertEquals("我的自定义名", result.roomTitle)
        assertEquals("", result.roomAnchor)
        assertEquals("123456", result.roomPreviewId)
    }

    @Test fun autofillNeverCrossesRoomsOrOverwritesSaveInProgress() {
        val f = CreateDraft(mode = RoomMode.NEW).editRoomInput("123456")
        val preview = RoomPreview("123456", "公开标题", "公开主播")
        val ok = f.applyRoomPreview(f.roomInputRevision, preview)
        assertEquals("公开标题", ok.roomTitle)
        assertEquals("公开主播", ok.roomAnchor)
        val next = ok.editRoomInput("234567")
        assertEquals("", next.roomTitle)
        assertNull(next.roomPreviewId)
        assertEquals(next, next.applyRoomPreview(f.roomInputRevision, preview))
        val saving = f.requestSave()!!
        assertEquals(saving, saving.applyRoomPreview(f.roomInputRevision, preview))
    }
}
