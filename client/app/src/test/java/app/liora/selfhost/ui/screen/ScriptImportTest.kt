package app.liora.selfhost.ui.screen

import app.liora.selfhost.di.NetworkModule
import app.liora.selfhost.network.*
import kotlinx.coroutines.runBlocking
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import okio.Buffer
import org.junit.Assert.*
import org.junit.Test

class ScriptImportTest {
    @Test fun boundedReader() {
        assertThrows(IllegalArgumentException::class.java) { readDocument(byteArrayOf().inputStream()) }
        assertThrows(IllegalArgumentException::class.java) { readDocument(ByteArray(MAX_FILE_BYTES + 1).inputStream()) }
        assertEquals(MAX_FILE_BYTES, readDocument(ByteArray(MAX_FILE_BYTES).inputStream()).size)
    }

    @Test fun onlyConfirmedAiCanPreselect() {
        val p = ScriptPreview(listOf("欢迎大家", "欢迎大家", "已有", "乱码�", "长".repeat(301), "再见").map { ScriptCandidate(it) },
            existing_indices = listOf(2))
        assertEquals(setOf(0, 5), p.selectable())
        assertTrue(p.initialSelection(true).isEmpty())
        assertTrue(p.copy(ai_status = "unavailable").initialSelection(true).isEmpty())
        assertTrue(p.copy(ai_status = "complete").initialSelection(false).isEmpty())
        assertEquals(setOf(0, 5), p.copy(ai_status = "complete").initialSelection(true))
    }

    @Test fun previewAndCommitWireFormat() = runBlocking {
        val requests = mutableListOf<Pair<okhttp3.Request, String>>()
        val client = OkHttpClient.Builder().addInterceptor { chain ->
            val request = chain.request()
            val data = Buffer().also { request.body!!.writeTo(it) }.readUtf8()
            requests.add(request to data)
            val reply = if (requests.size == 1) {
                """{"items":[{"text":"试播","role":"assistant","priority":4,"keywords":["试"]}],"layout":{},"ai_status":"complete"}"""
            } else """{"created":1,"skipped_existing":0,"skipped_invalid":0}"""
            Response.Builder().request(request).protocol(Protocol.HTTP_1_1).code(200).message("OK")
                .body(reply.toResponseBody()).build()
        }.build()
        val api = NetworkModule.provideApi(NetworkModule.provideRetrofit(client))
        val part = MultipartBody.Part.createFormData("file", "upload.txt", "试播".toRequestBody())
        val tag = IdentityTag(9L)
        val preview = api.previewScripts(part, 7, true, tag)
        val result = api.commitScripts(ScriptImport(preview.items, 7), tag)
        assertEquals(1, result.created)
        assertEquals("true", requests[0].first.url.queryParameter("ai_review"))
        assertEquals("7", requests[0].first.url.queryParameter("room_id"))
        assertTrue(requests[0].second.contains("upload.txt"))
        assertTrue(requests[0].second.contains("试播"))
        assertEquals(tag, requests[0].first.tag(IdentityTag::class.java))
        assertEquals(tag, requests[1].first.tag(IdentityTag::class.java))
        val body = NetworkModule.json.decodeFromString<ScriptImport>(requests[1].second)
        assertEquals(7, body.room_id)
        assertEquals("assistant", body.items.single().role)
        assertEquals(4, body.items.single().priority)
        assertEquals(listOf("试"), body.items.single().keywords)
    }
}
