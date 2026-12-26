package app.liora.selfhost.wordimport

import app.liora.selfhost.di.NetworkModule
import app.liora.selfhost.network.IdentityTag
import kotlinx.coroutines.runBlocking
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import okio.Buffer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class WordImportApiWireTest {

    private data class Captured(val request: okhttp3.Request, val body: String)

    private fun buildApi(handler: (okhttp3.Request) -> String): Pair<WordImportApi, MutableList<Captured>> {
        val captured = mutableListOf<Captured>()
        val client = OkHttpClient.Builder().addInterceptor { chain ->
            val request = chain.request()
            val body = Buffer().also { request.body?.writeTo(it) }.readUtf8()
            captured.add(Captured(request, body))
            val reply = handler(request)
            Response.Builder()
                .request(request)
                .protocol(Protocol.HTTP_1_1)
                .code(200)
                .message("OK")
                .body(reply.toResponseBody())
                .build()
        }.build()
        val retrofit = NetworkModule.provideRetrofit(client)
        return retrofit.create(WordImportApi::class.java) to captured
    }

    @Test fun `契约路径与查询参数对齐冻结接口`() = runBlocking {
        var route = ""
        val (api, captured) = buildApi { req ->
            route = req.method + " " + req.url.encodedPath
            when {
                req.url.encodedPath.endsWith("/word/config") -> """{"enabled":true,"paid_enabled":false,"faq_export_enabled":false,"templates":[]}"""
                req.url.encodedPath.endsWith("/word/jobs") -> """{"job_id":"j-1","status":"queued"}"""
                req.url.encodedPath.endsWith("/sources/s1") -> """{"source_id":"s1","text":"原文片段"}"""
                req.url.encodedPath.endsWith("/facts/f1") -> """{"revision":4,"affected_item_ids":["i-1"]}"""
                req.url.encodedPath.endsWith("/regenerate") -> """{"item":{"item_id":"i-2","draft_text":"新稿"},"revision":5}"""
                req.url.encodedPath.endsWith("/commit") -> """{"receipt":{"created_ids":["i-1"],"skipped":[],"blocked":[]},"revision":6}"""
                req.url.encodedPath.endsWith("/cancel") -> ""
                else -> """{"job_id":"j-1","status":"committable","revision":3,"items":[],"facts":[],"committable_ids":[]}"""
            }
        }
        val tag = IdentityTag(9L)

        val config = api.wordConfig(tag)
        assertTrue(config.enabled)

        val part = MultipartBody.Part.createFormData("file", "upload.docx", "文档内容".toRequestBody())
        val formField = { value: String -> value.toRequestBody(MultipartBody.FORM) }
        val created = api.createJob(part, formField("7"), formField("hotel_v1"), formField("wi-abc"), tag)
        assertEquals("j-1", created.job_id)

        val detail = api.jobDetail("j-1", 20, 20, tag)
        assertEquals(3, detail.revision)

        val source = api.source("j-1", "s1", tag)
        assertEquals("原文片段", source.text)

        val ack = api.patchFact("j-1", "f1", WordFactPatchBody(3, "confirmed"), tag)
        assertEquals(4, ack.revision)

        val regen = api.regenerateItem("j-1", "i-2", WordRegenBody(5), tag)
        assertEquals(5, regen.revision)

        val commit = api.commit("j-1", WordCommitBody(6, 7, listOf("i-1"), "wi-abc"), tag)
        assertEquals(listOf("i-1"), commit.receipt.created_ids)

        api.cancelJob("j-1", tag)

        val paths = captured.map { it.request.method + " " + it.request.url.encodedPath }
        assertTrue(paths.contains("GET /api/v1/scripts/import/word/config"))
        assertTrue(paths.contains("POST /api/v1/scripts/import/word/jobs"))
        assertTrue(paths.contains("GET /api/v1/scripts/import/word/jobs/j-1"))
        assertTrue(paths.contains("GET /api/v1/scripts/import/word/jobs/j-1/sources/s1"))
        assertTrue(paths.contains("PATCH /api/v1/scripts/import/word/jobs/j-1/facts/f1"))
        assertTrue(paths.contains("POST /api/v1/scripts/import/word/jobs/j-1/items/i-2/regenerate"))
        assertTrue(paths.any { it == "POST /api/v1/scripts/import/word/jobs/j-1/commit" })
        assertTrue(paths.any { it == "POST /api/v1/scripts/import/word/jobs/j-1/cancel" })

        val jobBody = captured.first { it.request.url.encodedPath.endsWith("/word/jobs") }.body
        assertTrue(jobBody.contains("name=\"room_id\""))
        assertTrue(jobBody.contains("7"))
        assertTrue(jobBody.contains("name=\"template_id\""))
        assertTrue(jobBody.contains("hotel_v1"))
        assertTrue(jobBody.contains("name=\"idempotency_key\""))
        assertTrue(jobBody.contains("wi-abc"))
        assertTrue(jobBody.contains("upload.docx"))
        assertTrue(jobBody.contains("文档内容"))

        val detailReq = captured.first { it.request.url.encodedPath.endsWith("/jobs/j-1") && it.request.method == "GET" }.request
        assertEquals("20", detailReq.url.queryParameter("offset"))
        assertEquals("20", detailReq.url.queryParameter("limit"))

        val commitBody = NetworkModule.json.decodeFromString<WordCommitBody>(
            captured.first { it.request.url.encodedPath.endsWith("/commit") }.body,
        )
        assertEquals(6, commitBody.revision)
        assertEquals(7, commitBody.room_id)
        assertEquals(listOf("i-1"), commitBody.item_ids)
        assertEquals("wi-abc", commitBody.idempotency_key)

        captured.forEach { assertEquals(tag, it.request.tag(IdentityTag::class.java)) }
    }

    @Test fun `按键回查路由携带建单键或提交键查询参数`() = runBlocking {
        val (api, captured) = buildApi { _ ->
            """{"job_id":"j-9","status":"committed","revision":4,"receipt":{"created_ids":["i1"]}}"""
        }
        val tag = IdentityTag(1L)

        val byCreate = api.jobByKey("wi-abc", tag)
        assertEquals("j-9", byCreate.job_id)
        val byCommit = api.jobByKey("wc-123", tag)
        assertEquals("j-9", byCommit.job_id)

        val createReq = captured.first {
            it.request.url.encodedPath.endsWith("/jobs/by-key") &&
                it.request.url.queryParameter("key") == "wi-abc"
        }.request
        assertEquals("wi-abc", createReq.url.queryParameter("key"))
        val commitReq = captured.first { it.request.url.queryParameter("key") == "wc-123" }.request
        assertEquals("wc-123", commitReq.url.queryParameter("key"))
        captured.forEach { assertEquals(tag, it.request.tag(IdentityTag::class.java)) }
    }

    @Test fun `任务详情与回执字段按契约解码`() = runBlocking {
        val (api, _) = buildApi { _ ->
            """
            {
              "job_id":"j-9","status":"committable","stage":"review","revision":4,"room_id":7,
              "template_id":"annual_card_v1","template_version":"v1","doc_sha256":"abc",
              "items":[{
                "item_id":"i-1","job_id":"j-9","revision":4,"source_text":"原文","facts_text":"事实",
                "draft_text":"成稿","step":"卖点","role":"anchor","trigger":"always","keywords":["周末"],
                "source_ids":["s1"],"fact_ids":["f1"],"status":"committable","blocking_reason":""
              }],
              "facts":[{
                "fact_id":"f1","job_id":"j-9","product":"海景房","attribute":"price","raw_value":"599元",
                "normalized_value":"599","unit":"元","time_cond":"周末","conditions":["节假日除外"],
                "source_ids":["s1"],"status":"extracted","origin":"word","note":"待核"
              }],
              "committable_ids":["i-1"],"reasons":[],"cost":{"requests":0,"input_tokens":0,"output_tokens":0,"amount_cny":"0.00","budget_exhausted":false},
              "expires_at":"2026-12-19T00:00:00"
            }
            """.trimIndent()
        }
        val detail = api.jobDetail("j-9", 0, 20, IdentityTag(1L))
        assertEquals("j-9", detail.job_id)
        assertEquals(4, detail.revision)
        assertEquals("海景房", detail.facts.single().product)
        assertEquals("599元", detail.facts.single().raw_value)
        assertEquals("i-1", detail.items.single().item_id)
        assertEquals("成稿", detail.items.single().draft_text)
        assertEquals("0.00", detail.cost.amount_cny)
    }
}
