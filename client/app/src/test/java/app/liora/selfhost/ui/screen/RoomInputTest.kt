package app.liora.selfhost.ui.screen

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class RoomInputTest {
    @Test
    fun `plain numeric and dotted ids are numbers`() {
        assertEquals(RoomInput.Number("123456"), RoomInput.parse("123456"))
        assertEquals(RoomInput.Number("123.456"), RoomInput.parse(" 123.456 "))
        assertEquals(RoomInput.Number("00123.450"), RoomInput.parse("00123.450"))
    }

    @Test
    fun `fullwidth digits and dot normalize`() {
        assertEquals(RoomInput.Number("123.456"), RoomInput.parse("１２３．４５６"))
        assertEquals(RoomInput.Number("123.456"), RoomInput.parse("123。456"))
        assertEquals(RoomInput.Number("8899"), RoomInput.parse("８８９９"))
    }

    @Test
    fun `http and https links are links`() {
        assertEquals(
            RoomInput.Link("https://live.douyin.com/123456"),
            RoomInput.parse("https://live.douyin.com/123456"),
        )
        assertEquals(
            RoomInput.Link("http://v.douyin.com/abc/"),
            RoomInput.parse("  http://v.douyin.com/abc/  "),
        )
    }

    @Test
    fun `empty input is empty`() {
        assertEquals(RoomInput.Empty, RoomInput.parse(""))
        assertEquals(RoomInput.Empty, RoomInput.parse("   "))
    }

    @Test
    fun `share copy sends only one supported link, never the pasted text`() {
        assertEquals(RoomInput.Link("https://live.douyin.com/123456"), RoomInput.parse("复制打开抖音看看 https://live.douyin.com/123456"))
        assertEquals(RoomInput.Link("https://v.douyin.com/ABC/"), RoomInput.parse("5:/ t@E 12/10 【门店】https://v.douyin.com/ABC/。复制"))
        assertEquals(RoomInput.Invalid, RoomInput.parse("5:/ t@E 12/10 【只有口令】"))
        assertEquals(RoomInput.Invalid, RoomInput.parse("https://v.douyin.com/a/ https://v.douyin.com/b/"))
        assertEquals(RoomInput.Invalid, RoomInput.parse("https://v.douyin.com.example/a/"))
        assertEquals(RoomInput.Invalid, RoomInput.parse("https://x@live.douyin.com/1234"))
        assertEquals(RoomInput.Invalid, RoomInput.parse("https://live.douyin.com:4444/1234"))
        assertEquals(RoomInput.Invalid, RoomInput.parse("live.douyin.com/123456"))
    }

    @Test
    fun `malformed numbers and links are invalid`() {
        listOf("123abc", "12 34", ".", "123.", ".456", "123..456", "1".repeat(65), "1".repeat(64) + ".1").forEach {
            assertEquals("expect invalid: $it", RoomInput.Invalid, RoomInput.parse(it))
        }
        assertEquals(RoomInput.Invalid, RoomInput.parse("https://"))
        assertEquals(RoomInput.Invalid, RoomInput.parse("https://a b.com/x"))
        assertEquals(RoomInput.Invalid, RoomInput.parse("ftp://live.douyin.com/1"))
    }

    @Test
    fun `64 char id boundary accepted`() {
        val id = "1".repeat(64)
        assertTrue(RoomInput.parse(id) is RoomInput.Number)
        assertEquals(RoomInput.Number(id), RoomInput.parse(id))
    }
}