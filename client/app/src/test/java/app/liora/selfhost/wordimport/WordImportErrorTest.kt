package app.liora.selfhost.wordimport

import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.HttpException
import retrofit2.Response

class WordImportErrorTest {

    private fun httpException(code: Int, body: String? = null): HttpException {
        val errorBody = (body ?: "").toResponseBody()
        val response: Response<Unit> = Response.error(code, errorBody)
        return HttpException(response)
    }

    @Test fun `403 分流为开关关闭`() {
        val error = mapWordError(httpException(403))
        assertTrue(error is WordImportError.Disabled)
        assertTrue(error.userMessage().contains("向导"))
    }

    @Test fun `409 分流为修订冲突 提示重新核对`() {
        val error = mapWordError(httpException(409))
        assertTrue(error is WordImportError.RevisionConflict)
        assertEquals("内容已更新，请重新核对", error.userMessage())
    }

    @Test fun `400 整批未写入 采用服务端中文明细`() {
        val error = mapWordError(httpException(400, """{"detail":"价格与日期冲突，本批未写入"}"""))
        assertTrue(error is WordImportError.Rejected)
        assertEquals("价格与日期冲突，本批未写入", error.userMessage())
    }

    @Test fun `400 无中文明细时回退通用中文提示`() {
        val error = mapWordError(httpException(400, """{"detail":"price mismatch"}"""))
        assertTrue(error is WordImportError.Rejected)
        assertTrue(error.userMessage().contains("未写入"))
    }

    @Test fun `410 来源已清理分流为原文不可再看`() {
        val error = mapWordError(httpException(410))
        assertTrue(error is WordImportError.SourceUnavailable)
        assertTrue(error.userMessage().contains("原文"))
    }

    @Test fun `404 分流为内容不存在或已清理中文提示`() {
        val error = mapWordError(httpException(404))
        assertTrue(error is WordImportError.Rejected)
        assertTrue(error.userMessage().contains("清理"))
    }

    @Test fun `5xx 与网络错误走通用兜底`() {
        val server = mapWordError(httpException(500))
        assertTrue(server is WordImportError.Unknown)
        val io = mapWordError(java.io.IOException("network"))
        assertTrue(io is WordImportError.Unknown)
    }
}
