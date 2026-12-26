package app.liora.selfhost.wordimport

import kotlinx.serialization.KSerializer
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.builtins.MapSerializer
import kotlinx.serialization.builtins.serializer
import kotlinx.serialization.descriptors.PrimitiveKind
import kotlinx.serialization.descriptors.PrimitiveSerialDescriptor
import kotlinx.serialization.descriptors.SerialDescriptor
import kotlinx.serialization.encoding.Decoder
import kotlinx.serialization.encoding.Encoder
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.decodeFromJsonElement
import kotlinx.serialization.json.JsonDecoder
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

/**
 * 双向兼容解码：服务端 WIP 下发的字段形状比冻结契约更丰富（整数主键、字符串数组、字典、金额数字），
 * 这里同时接受数字 / 字符串 / 数组 / 标量，避免因形状差异整条任务解码失败。
 */

/** 主键类字段：数字或字符串都解码为字符串。 */
internal object LenientIdSerializer : KSerializer<String> {
    override val descriptor: SerialDescriptor =
        PrimitiveSerialDescriptor("app.liora.selfhost.wordimport.LenientId", PrimitiveKind.STRING)

    override fun serialize(encoder: Encoder, value: String) {
        encoder.encodeString(value)
    }

    override fun deserialize(decoder: Decoder): String {
        val element = (decoder as JsonDecoder).decodeJsonElement()
        return when (element) {
            is JsonPrimitive -> element.content
            is JsonArray -> element.joinToString(",") { primitiveContent(it) }
            is JsonObject -> element.toString()
            JsonNull -> ""
        }
    }

    private fun primitiveContent(element: JsonElement): String =
        (element as? JsonPrimitive)?.content.orEmpty()
}

/** 字符串数组：接受数组、标量字符串或空值；标量按单元素列表处理。 */
internal object StringListSerializer : KSerializer<List<String>> {
    private val delegate = ListSerializer(String.serializer())

    override val descriptor: SerialDescriptor = delegate.descriptor

    override fun serialize(encoder: Encoder, value: List<String>) {
        delegate.serialize(encoder, value)
    }

    override fun deserialize(decoder: Decoder): List<String> {
        val element = (decoder as JsonDecoder).decodeJsonElement()
        return when (element) {
            is JsonArray -> element.map { (it as? JsonPrimitive)?.content?.takeIf { c -> c.isNotBlank() } ?: "" }
            is JsonPrimitive -> element.content.takeIf { it.isNotBlank() }?.let { listOf(it) } ?: emptyList()
            else -> emptyList()
        }
    }
}

/** 阻断原因字典：`{item_id: [reason]}`；值兼容数组或标量字符串。 */
internal object ReasonsMapSerializer : KSerializer<Map<String, List<String>>> {
    private val delegate = MapSerializer(String.serializer(), ListSerializer(String.serializer()))

    override val descriptor: SerialDescriptor = delegate.descriptor

    override fun serialize(encoder: Encoder, value: Map<String, List<String>>) {
        delegate.serialize(encoder, value)
    }

    override fun deserialize(decoder: Decoder): Map<String, List<String>> {
        val element = (decoder as JsonDecoder).decodeJsonElement()
        if (element !is JsonObject) return emptyMap()
        return element.mapValues { (_, value) ->
            when (value) {
                is JsonArray -> value.map { (it as? JsonPrimitive)?.content.orEmpty() }
                is JsonPrimitive -> listOf(value.content)
                else -> emptyList()
            }
        }
    }
}

/** 审核稿字段：服务端字段名尚未冻结，兼容数组、含 items/rows 的对象，以及多种别名键；缺失兜底空列表。 */
internal object ReviewDraftSerializer : KSerializer<List<WordReviewItem>> {
    private val delegate = ListSerializer(WordReviewItem.serializer())
    private val json = kotlinx.serialization.json.Json { ignoreUnknownKeys = true }

    override val descriptor: SerialDescriptor = delegate.descriptor

    override fun serialize(encoder: Encoder, value: List<WordReviewItem>) {
        delegate.serialize(encoder, value)
    }

    override fun deserialize(decoder: Decoder): List<WordReviewItem> {
        val element = (decoder as JsonDecoder).decodeJsonElement()
        val list = when (element) {
            is JsonArray -> element
            is JsonObject -> {
                val aliasValue = ALIASES.firstNotNullOfOrNull { element[it] }
                when (aliasValue) {
                    is JsonArray -> aliasValue
                    is JsonObject -> aliasValue["items"] ?: aliasValue["rows"]
                    else -> element["items"] ?: element["rows"]
                } as? JsonArray
            }
            JsonNull -> null
            else -> null
        } ?: return emptyList()
        return list.mapNotNull { el ->
            runCatching { json.decodeFromJsonElement(WordReviewItem.serializer(), el) }.getOrNull()
        }
    }

    private val ALIASES = listOf(
        "review_draft", "faq_review", "review_items", "faq_items",
        "review", "faq_draft", "review_rows", "faq_review_items",
    )
}

/** 任务详情回执：对象 / null / 缺失都兜住；解码失败回 null，由上层给中文提示而不是拼条目 ID。 */
@OptIn(kotlinx.serialization.ExperimentalSerializationApi::class)
internal object ReceiptSerializer : KSerializer<WordCommitReceipt?> {
    private val delegate = WordCommitReceipt.serializer()
    private val json = kotlinx.serialization.json.Json { ignoreUnknownKeys = true }

    override val descriptor: SerialDescriptor = delegate.descriptor

    override fun serialize(encoder: Encoder, value: WordCommitReceipt?) {
        if (value == null) encoder.encodeNull() else delegate.serialize(encoder, value)
    }

    override fun deserialize(decoder: Decoder): WordCommitReceipt? {
        val element = (decoder as JsonDecoder).decodeJsonElement()
        if (element is JsonNull) return null
        val obj = element as? JsonObject ?: return null
        return runCatching { json.decodeFromJsonElement(delegate, obj) }.getOrNull()
    }
}

/** 回执 ID 列表：字符串或数字都兼容解码为字符串；缺项 / null 兜住为空列表，不让整包解码失败。 */
internal object LenientStringListSerializer : KSerializer<List<String>> {
    private val delegate = ListSerializer(String.serializer())
    override val descriptor: SerialDescriptor = delegate.descriptor

    override fun serialize(encoder: Encoder, value: List<String>) {
        delegate.serialize(encoder, value)
    }

    override fun deserialize(decoder: Decoder): List<String> {
        val element = (decoder as JsonDecoder).decodeJsonElement()
        if (element !is JsonArray) return emptyList()
        return element.mapNotNull { item ->
            when (item) {
                is JsonNull -> null
                is JsonPrimitive -> item.content
                else -> null
            }
        }
    }
}

/** 金额：数字或字符串都解码为原始字符串，展示层再格式化两位小数。 */
internal object LenientMoneySerializer : KSerializer<String> {
    override val descriptor: SerialDescriptor =
        PrimitiveSerialDescriptor("app.liora.selfhost.wordimport.LenientMoney", PrimitiveKind.STRING)

    override fun serialize(encoder: Encoder, value: String) {
        encoder.encodeString(value)
    }

    override fun deserialize(decoder: Decoder): String {
        val element = (decoder as JsonDecoder).decodeJsonElement()
        return when (element) {
            is JsonPrimitive -> element.content
            JsonNull -> "0.00"
            else -> element.toString()
        }
    }
}
