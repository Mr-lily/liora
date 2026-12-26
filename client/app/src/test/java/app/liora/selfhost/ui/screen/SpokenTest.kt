package app.liora.selfhost.ui.screen

import app.liora.selfhost.di.NetworkModule
import app.liora.selfhost.network.*
import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import okio.Buffer
import org.junit.Assert.*
import org.junit.Test

class SpokenTest {
    private val row = SpokenRow(12, "a".repeat(64), "请留下出发城市", "问出发地", "anchor", null,
        alternatives = listOf("从哪儿出发呀？", "你从哪儿走？"))

    @Test fun noImplicitSelectionAndEditsInvalidateConsent() {
        val initial = SpokenState(ids = (1..17).toList())
        assertTrue(initial.next)
        assertEquals((1..8).toList(), initial.page)
        assertEquals(listOf(17), initial.copy(offset = 16).page)
        assertEquals(0, initial.changes)
        val accepted = initial.choose(row, "accept")
        assertEquals("accept", accepted.decisions[12]?.action)
        val edited = accepted.edited(row, "报个出发城市吧。")
        assertEquals(0, edited.changes)
        assertEquals("edit", edited.choose(row, "accept").decisions[12]?.action)
        assertEquals(0, accepted.choose(row, "keep").changes)
        assertTrue(accepted.choose(row, "accept").decisions.isEmpty())
        assertEquals("", initial.choose(row, "restore").decisions[12]?.text)
    }

    @Test fun legacyReceiptHasNoGuessedIds() {
        val receipt = NetworkModule.json.decodeFromString<ImportResult>(
            """{"created":2,"skipped_existing":1,"skipped_invalid":0}""")
        assertTrue(receipt.created_ids.isEmpty())
    }

    @Test fun wireUsesIdentityAndExplicitVersions() = runBlocking {
        val requests = mutableListOf<Pair<okhttp3.Request, String>>()
        val client = OkHttpClient.Builder().addInterceptor { chain ->
            val req = chain.request()
            val buf = Buffer()
            req.body!!.writeTo(buf)
            requests.add(req to buf.readUtf8())
            val reply = if (req.url.encodedPath.endsWith("apply")) """{"changed":1}"""
                else NetworkModule.json.encodeToString(SpokenPreview.serializer(), SpokenPreview(listOf(row), "test"))
            Response.Builder().request(req).protocol(Protocol.HTTP_1_1).code(200).message("OK")
                .body(reply.toResponseBody()).build()
        }.build()
        val api = NetworkModule.provideApi(NetworkModule.provideRetrofit(client))
        val tag = IdentityTag(123L)
        val checked = api.spokenPreview(SpokenRequest(listOf(12)), tag)
        assertEquals(row, checked.items.single())
        api.spokenPreview(SpokenRequest(listOf(12), listOf(row.version)), tag)
        val choice = SpokenDecision(12, row.version, "accept", row.alternatives.first())
        assertEquals(1, api.spokenApply(SpokenApply(listOf(choice)), tag).changed)
        assertTrue(requests.all { it.first.tag(IdentityTag::class.java) == tag })
        assertNull(NetworkModule.json.decodeFromString<SpokenRequest>(requests[0].second).versions)
        assertEquals(listOf(row.version), NetworkModule.json.decodeFromString<SpokenRequest>(requests[1].second).versions)
        assertEquals(choice, NetworkModule.json.decodeFromString<SpokenApply>(requests[2].second).items.single())
    }
}
