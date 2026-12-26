package app.liora.selfhost.network

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.HttpException
import retrofit2.Response

class UserFacingErrorTest {
    private val realShareError = "无法从分享链接中解析直播间 ID：请粘贴完整的抖音直播分享链接或 live.douyin.com/<id> 长链"

    @Test
    fun `server 400 chinese detail is shown verbatim including angle brackets`() {
        val body = """{"detail":"$realShareError"}"""
        assertEquals(realShareError, sanitizeServerDetail(body))
        assertEquals(realShareError, httpErrorMessage(400, body, "兜底"))
    }

    @Test
    fun `reflow detail is shown`() {
        val msg = "无法从该分享链接获取真实直播间编号，请改用直播间长链接（live.douyin.com/编号）"
        assertEquals(msg, sanitizeServerDetail("""{"detail":"$msg"}"""))
    }

    @Test
    fun `stack traces and english details are rejected`() {
        assertNull(sanitizeServerDetail("""{"detail":"Traceback (most recent call last):\n  File \"routes.py\""}"""))
        assertNull(sanitizeServerDetail("""{"detail":"ValueError: bad"}"""))
        assertNull(sanitizeServerDetail("""{"detail":"Internal error"}"""))
        assertNull(sanitizeServerDetail("""{"detail":"连接失败\n第二行"}"""))
        assertNull(sanitizeServerDetail("""{"detail":"字" + "很长".repeat(120)}"""))
        assertNull(sanitizeServerDetail("not json"))
        assertNull(sanitizeServerDetail("""{"detail":123}"""))
        assertEquals("提交的信息有误，请检查后重试", httpErrorMessage(400, """{"detail":"ValueError"}""", "兜底"))
    }

    @Test
    fun `text level sanitize keeps angle bracket and rejects controls`() {
        assertEquals(realShareError, sanitizeDetailText(realShareError))
        assertEquals("直播间不存在", sanitizeDetailText("  直播间不存在  "))
        assertNull(sanitizeDetailText("abc"))
        assertNull(sanitizeDetailText(""))
    }

    @Test
    fun `422 maps field names locally without english msg`() {
        val body = """{"detail":[{"loc":["body","share_url"],"msg":"Field required","type":"missing"}]}"""
        assertEquals("请粘贴完整有效的抖音直播分享链接", httpErrorMessage(422, body, "兜底"))
        val room = """{"detail":[{"loc":["query","room_id"],"msg":"String should have at most 64 characters","type":"string_too_long"}]}"""
        assertEquals("请填写 1 到 64 个字符的直播间编号", httpErrorMessage(422, room, "兜底"))
        val title = """{"detail":[{"loc":["body","title"],"msg":"String should have at most 64 characters","type":"string_too_long"}]}"""
        assertEquals("直播间名称不能超过 64 个字", httpErrorMessage(422, title, "兜底"))
        val anchor = """{"detail":[{"loc":["query","anchor_name"],"msg":"String should have at most 64 characters","type":"string_too_long"}]}"""
        assertEquals("主播名称不能超过 64 个字", httpErrorMessage(422, anchor, "兜底"))
        val unknown = """{"detail":[{"loc":["body","foo"],"msg":"bad","type":"value_error"}]}"""
        assertEquals("提交的信息有误，请检查后重试", httpErrorMessage(422, unknown, "兜底"))
        assertEquals("提交的信息有误，请检查后重试", httpErrorMessage(422, null, "兜底"))
    }

    @Test
    fun `other http codes keep chinese fallbacks and fallback parameter`() {
        assertEquals("登录凭据无效或已过期，请重新登录", httpErrorMessage(401, null, "兜底"))
        assertEquals("没有操作权限，请联系管理员", httpErrorMessage(403, null, "兜底"))
        assertEquals("请求的内容不存在，请刷新后重试", httpErrorMessage(404, null, "兜底"))
        assertEquals("当前状态不允许此操作，请刷新后重试", httpErrorMessage(409, null, "兜底"))
        assertEquals("操作过于频繁，请稍后重试", httpErrorMessage(429, null, "兜底"))
        assertEquals("服务端暂时无法处理请求，请稍后重试", httpErrorMessage(503, null, "兜底"))
        assertEquals("兜底", httpErrorMessage(418, """{"detail":"haha"}""", "兜底"))
    }

    @Test
    fun `http exception mapping goes through error body`() {
        val body = okhttp3.ResponseBody.create(null, """{"detail":"$realShareError"}""")
        val err = HttpException(Response.error<Any>(400, body))
        assertEquals(realShareError, err.toUserMessage("兜底"))
    }

    @Test
    fun `all fallback constants contain chinese only`() {
        val src = java.io.File("src/main/java/app/liora/selfhost/network/UserFacingError.kt")
        if (!src.exists()) return
        val text = src.readText()
        val chineseQuoted = Regex("\"([^\"\\n]*[\\u4e00-\\u9fff][^\"\\n]*)\"").findAll(text).map { it.groupValues[1] }
        chineseQuoted.forEach { msg ->
            assertTrue("不应含拉丁字母: $msg", !msg.contains(Regex("[A-Za-z]")))
        }
    }
}