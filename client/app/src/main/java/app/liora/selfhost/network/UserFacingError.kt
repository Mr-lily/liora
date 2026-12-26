package app.liora.selfhost.network

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonPrimitive
import retrofit2.HttpException
import java.io.IOException
import java.net.SocketTimeoutException

/** 仅转换界面提示，不修改异常、接口响应或协议字段。 */
private const val HTTP_FALLBACK_400_422 = "提交的信息有误，请检查后重试"
private const val HTTP_FALLBACK_401 = "登录凭据无效或已过期，请重新登录"
private const val HTTP_FALLBACK_403 = "没有操作权限，请联系管理员"
private const val HTTP_FALLBACK_404 = "请求的内容不存在，请刷新后重试"
private const val HTTP_FALLBACK_409 = "当前状态不允许此操作，请刷新后重试"
private const val HTTP_FALLBACK_429 = "操作过于频繁，请稍后重试"
private const val HTTP_FALLBACK_5XX = "服务端暂时无法处理请求，请稍后重试"
private const val HTTP_FALLBACK_TIMEOUT = "连接超时，请检查网络和服务端地址后重试"
private const val HTTP_FALLBACK_IO = "无法连接服务端，请检查网络和服务端地址"

private val detailJson = Json { ignoreUnknownKeys = true; isLenient = true }
private val cjkRegex = Regex("[\\u4e00-\\u9fff]")
private val controlRegex = Regex("[\\u0000-\\u001f\\u007f]")
private val stackMarkers = listOf("Traceback", "Exception", "Error", "File \"")

private val validationFields = mapOf(
    "share_url" to "请粘贴完整有效的抖音直播分享链接",
    "room_id" to "请填写 1 到 64 个字符的直播间编号",
    "title" to "直播间名称不能超过 64 个字",
    "anchor_name" to "主播名称不能超过 64 个字",
    "phone" to "请填写正确的手机号",
    "password" to "请填写正确的密码",
    "name" to "请填写正确的名称",
    "text" to "请填写正文内容",
)

/** 只接受 JSON `detail` 字符串里的短中文业务提示；堆栈、英文异常、控制字符一律丢弃。 */
internal fun sanitizeServerDetail(body: String?): String? {
    val raw = body?.trim().orEmpty()
    if (raw.isEmpty() || !raw.startsWith("{") || !raw.endsWith("}")) return null
    val detail = runCatching {
        val element = (detailJson.parseToJsonElement(raw) as? JsonObject)?.get("detail")
        (element as? JsonPrimitive)?.takeIf { it.isString }?.content
    }.getOrNull() ?: return null
    return sanitizeDetailText(detail)
}

/** 文本级清洗：供契约测试与 JSON 解析共用，避免把 `<` 这类正常字符误杀（例如 live.douyin.com/<id>）。 */
internal fun sanitizeDetailText(text: String): String? {
    val value = text.trim()
    if (value.isEmpty() || value.length > 200) return null
    if (!cjkRegex.containsMatchIn(value)) return null
    if (controlRegex.containsMatchIn(value)) return null
    if (stackMarkers.any { value.contains(it) }) return null
    return value
}

/** 422 只按 loc 字段名本地映射中文，不直出英文 msg。 */
internal fun mapValidationError(body: String?): String? {
    val raw = body?.trim().orEmpty()
    if (raw.isEmpty()) return null
    val items = runCatching {
        val detail = (detailJson.parseToJsonElement(raw) as? JsonObject)?.get("detail") as? JsonArray
        detail?.mapNotNull { item ->
            val obj = item as? JsonObject ?: return@mapNotNull null
            val loc = (obj["loc"] as? JsonArray)?.mapNotNull { (it as? JsonPrimitive)?.content }
            val field = loc?.lastOrNull { it != "body" && it != "query" && it != "path" }
            field?.let { validationFields[it] }
        }.orEmpty().distinct().take(2).joinToString("；").takeIf { it.isNotBlank() }
    }.getOrNull()
    return items
}

internal fun httpErrorMessage(code: Int, errorBody: String?, fallback: String): String = when (code) {
    400 -> sanitizeServerDetail(errorBody) ?: HTTP_FALLBACK_400_422
    422 -> mapValidationError(errorBody) ?: HTTP_FALLBACK_400_422
    401 -> HTTP_FALLBACK_401
    403 -> HTTP_FALLBACK_403
    404 -> HTTP_FALLBACK_404
    409 -> HTTP_FALLBACK_409
    429 -> HTTP_FALLBACK_429
    in 500..599 -> HTTP_FALLBACK_5XX
    else -> fallback
}

fun Throwable.toUserMessage(fallback: String): String = when (this) {
    is HttpException -> httpErrorMessage(code(), runCatching { response()?.errorBody()?.string() }.getOrNull(), fallback)
    is SocketTimeoutException -> HTTP_FALLBACK_TIMEOUT
    is IOException -> HTTP_FALLBACK_IO
    else -> fallback
}
/** 登录请求不依赖既有令牌。仅展示已知原因，不回显上游任意内容。 */
internal fun loginErrorMessage(code: Int, body: String?): String = when (code) {
    401 -> "手机号或密码错误，请核对账号和当前服务器"
    403 -> if (sanitizeServerDetail(body) == "账号已被禁用") "账号已被禁用，请联系管理员" else "当前服务器拒绝登录，请联系管理员"
    429 -> sanitizeServerDetail(body)?.takeIf { it.matches(Regex("登录失败次数过多，请 [0-9]+ 秒后再试")) }
        ?: "登录尝试过于频繁，请稍后再试"
    404 -> "找不到登录接口，请检查服务器地址"
    400, 422 -> "登录信息格式有误，请检查手机号和密码"
    else -> httpErrorMessage(code, body, "登录失败，请稍后重试")
}

internal fun Throwable.loginMessage(): String = when (this) {
    is HttpException -> loginErrorMessage(code(), runCatching { response()?.errorBody()?.string() }.getOrNull())
    is java.net.UnknownHostException -> "无法解析服务器地址，请检查网络和服务器地址"
    is javax.net.ssl.SSLException -> "安全连接失败，请检查服务器证书和手机时间"
    is java.net.ConnectException -> "连接服务器失败，请检查服务器地址和端口"
    else -> toUserMessage("登录失败，请稍后重试")
}
