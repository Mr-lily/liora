package app.liora.selfhost.wordimport

import app.liora.selfhost.di.NetworkModule
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 双向兼容解码：服务端 WIP 下发更丰富的结构（整数主键、字符串数组、原因字典、金额数字），
 * 客户端必须同时接受数字 / 字符串 / 数组 / 标量两种形状。
 */
class WordImportCompatDecodeTest {

    private val json = NetworkModule.json

    // ---- job_id：数字与字符串 ----

    @Test fun `任务主键数字与字符串都解码为字符串`() {
        val numeric = json.decodeFromString<WordJobCreated>("""{"job_id":42,"status":"queued"}""")
        assertEquals("42", numeric.job_id)

        val textual = json.decodeFromString<WordJobCreated>("""{"job_id":"j-9","status":"queued"}""")
        assertEquals("j-9", textual.job_id)
    }

    @Test fun `任务详情主键数字与字符串都兼容`() {
        val numeric = json.decodeFromString<WordJobDetail>(
            """{"job_id":42,"status":"pending","revision":1}""",
        )
        assertEquals("42", numeric.job_id)

        val textual = json.decodeFromString<WordJobDetail>(
            """{"job_id":"j-9","status":"pending","revision":1}""",
        )
        assertEquals("j-9", textual.job_id)
    }

    // ---- blocking_reason：数组与标量 ----

    @Test fun `阻断原因数组与标量都解码为字符串列表`() {
        val array = json.decodeFromString<WordItem>(
            """{"item_id":"i1","blocking_reason":["价格待核对","日期冲突"]}""",
        )
        assertEquals(listOf("价格待核对", "日期冲突"), array.blocking_reason)

        val scalar = json.decodeFromString<WordItem>(
            """{"item_id":"i2","blocking_reason":"价格待核对"}""",
        )
        assertEquals(listOf("价格待核对"), scalar.blocking_reason)
    }

    // ---- section_path：数组与标量 ----

    @Test fun `出处层级数组与标量都解码为字符串列表`() {
        val array = json.decodeFromString<WordSource>(
            """{"source_id":"s1","section_path":["第三章","房型"]}""",
        )
        assertEquals(listOf("第三章", "房型"), array.section_path)

        val scalar = json.decodeFromString<WordSource>(
            """{"source_id":"s2","section_path":"第一章"}""",
        )
        assertEquals(listOf("第一章"), scalar.section_path)
    }

    // ---- reasons：字典 ----

    @Test fun `原因字典按条目解码 标量值也收成列表`() {
        val detail = json.decodeFromString<WordJobDetail>(
            """
            {
              "job_id":7,
              "status":"pending",
              "revision":1,
              "reasons":{
                "i1":["价格待核对"],
                "i2":"日期冲突"
              }
            }
            """.trimIndent(),
        )
        assertEquals(listOf("价格待核对"), detail.reasons["i1"])
        assertEquals(listOf("日期冲突"), detail.reasons["i2"])
    }

    // ---- amount_cny：数字与字符串 ----

    @Test fun `金额数字与字符串都解码为原始字符串`() {
        val numeric = json.decodeFromString<WordCost>("""{"amount_cny":0.05}""")
        assertEquals("0.05", numeric.amount_cny)

        val textual = json.decodeFromString<WordCost>("""{"amount_cny":"0.00"}""")
        assertEquals("0.00", textual.amount_cny)
    }

    @Test fun `usage 字段缺失按 script 兜住 显式值原样保留`() {
        val missing = json.decodeFromString<WordItem>("""{"item_id":"i1"}""")
        assertEquals("script", missing.usage)

        val faq = json.decodeFromString<WordItem>("""{"item_id":"i2","usage":"faq"}""")
        assertEquals("faq", faq.usage)
    }

    @Test fun `审核稿字段兼容数组 与对象包裹 items 两种形状 缺失兜底空列表`() {
        val array = json.decodeFromString<WordJobDetail>(
            """{"job_id":7,"status":"pending","review_draft":[{"faq_id":"f1","answer_text":"答案一"}]}""",
        )
        assertEquals("f1", array.review_items.single().faq_id)
        assertEquals("答案一", array.review_items.single().answer_text)

        val wrapped = json.decodeFromString<WordJobDetail>(
            """{"job_id":7,"status":"pending","review_draft":{"items":[{"faq_id":"f2","question_variants":["问法二"]}]}}""",
        )
        assertEquals("f2", wrapped.review_items.single().faq_id)
        assertEquals(listOf("问法二"), wrapped.review_items.single().question_variants)

        val absent = json.decodeFromString<WordJobDetail>("""{"job_id":7,"status":"pending"}""")
        assertTrue(absent.review_items.isEmpty())
    }

    @Test fun `详情回执对象与 committed 状态按契约解码`() {
        val detail = json.decodeFromString<WordJobDetail>(
            """
            {
              "job_id":7,"status":"committed","revision":4,"committed":true,
              "receipt":{"created_ids":["i1"],"skipped":["i2"],"blocked":[]}
            }
            """.trimIndent(),
        )
        assertEquals("7", detail.job_id)
        assertTrue(detail.committed)
        assertNotNull(detail.receipt)
        assertEquals(listOf("i1"), detail.receipt!!.created_ids)
        assertEquals(listOf("i2"), detail.receipt!!.skipped)
        assertTrue(detail.receipt!!.blocked.isEmpty())
    }

    @Test fun `回执 created_ids 为数字时兼容解码为字符串列表`() {
        val detail = json.decodeFromString<WordJobDetail>(
            """
            {
              "job_id":7,"status":"committed","revision":4,
              "receipt":{"created_ids":[101,102],"skipped":["i2"],"blocked":[]}
            }
            """.trimIndent(),
        )
        assertEquals(listOf("101", "102"), detail.receipt!!.created_ids)
        assertEquals(listOf("i2"), detail.receipt!!.skipped)
    }

    @Test fun `回执字段缺失或为 null 兜住为 null 不抛异常`() {
        val absent = json.decodeFromString<WordJobDetail>("""{"job_id":7,"status":"committed","revision":1}""")
        assertNull(absent.receipt)
        assertFalse(absent.committed)

        val nulled = json.decodeFromString<WordJobDetail>(
            """{"job_id":7,"status":"committed","receipt":null}""",
        )
        assertNull(nulled.receipt)
    }

    @Test fun `整包混合形状一次解码成功`() {
        val detail = json.decodeFromString<WordJobDetail>(
            """
            {
              "job_id":7,
              "status":"committable",
              "stage":"review",
              "revision":4,
              "room_id":7,
              "items":[{
                "item_id":"i-1","job_id":7,"revision":4,
                "source_text":"原文","facts_text":"事实","draft_text":"成稿",
                "status":"blocked","blocking_reason":["价格待核对"]
              }],
              "facts":[],
              "committable_ids":[],
              "reasons":{"i-1":["价格待核对"]},
              "cost":{"requests":1,"input_tokens":100,"output_tokens":20,"amount_cny":0.05,"budget_exhausted":false}
            }
            """.trimIndent(),
        )
        assertEquals("7", detail.job_id)
        assertTrue(WordImportPolicy.isBlocked(detail.items.single()))
        assertEquals(listOf("价格待核对"), detail.reasons["i-1"])
        assertEquals("￥0.05", WordImportPolicy.formatMoney(detail.cost.amount_cny))
    }
}
