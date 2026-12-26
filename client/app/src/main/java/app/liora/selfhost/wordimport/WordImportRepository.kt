package app.liora.selfhost.wordimport

import app.liora.selfhost.data.TokenStore
import app.liora.selfhost.network.AiliveApi
import app.liora.selfhost.network.IdentityTag
import app.liora.selfhost.network.SynthesizeResponse
import app.liora.selfhost.network.sanitizeServerDetail
import app.liora.selfhost.network.toUserMessage
import kotlinx.coroutines.flow.Flow
import okhttp3.MultipartBody
import retrofit2.HttpException
import retrofit2.Retrofit
import okhttp3.RequestBody.Companion.toRequestBody
import javax.inject.Inject
import javax.inject.Singleton

/**
 * 向导错误分流：403 开关关闭、409 修订冲突、400/422 整批未写入，其余走通用中文兜底。
 * 协议状态码不直接展示给用户。
 */
sealed class WordImportError {
    /** 服务端向导开关关闭：禁止新建与在途提交。 */
    data object Disabled : WordImportError()

    /** 修订号不符：相关条目已被改动，需重新核对，不沿用旧确认。 */
    data object RevisionConflict : WordImportError()

    /** 批次被整批拒绝（400/422）：本批未写入。 */
    data class Rejected(val message: String) : WordImportError()

    /** 原文出处已过期 / 清理（410）：终态或撤销名单后服务端只给最小元数据，不再回原文。 */
    data object SourceUnavailable : WordImportError()

    /** 网络、5xx 或未知错误。 */
    data class Unknown(val message: String) : WordImportError()

    fun userMessage(): String = when (this) {
        Disabled -> "Word 向导已在服务端关闭，请使用旧版文档导入"
        RevisionConflict -> "内容已更新，请重新核对"
        SourceUnavailable -> "原文出处已过期清理，不可再查看"
        is Rejected -> message
        is Unknown -> message
    }
}

internal fun mapWordError(t: Throwable): WordImportError {
    val http = t as? HttpException
    val code = http?.code()
    val body = runCatching { http?.response()?.errorBody()?.string() }.getOrNull()
    return when (code) {
        403 -> WordImportError.Disabled
        409 -> WordImportError.RevisionConflict
        410 -> WordImportError.SourceUnavailable
        404 -> WordImportError.Rejected("内容不存在或已被清理，请刷新后重试")
        400, 422 -> WordImportError.Rejected(
            sanitizeServerDetail(body) ?: "提交的信息有误，本批未写入，请检查后重试",
        )
        else -> WordImportError.Unknown(t.toUserMessage("操作失败，请稍后重试"))
    }
}

/** 一次身份快照：代次 + 根地址，两者任一变化都视为旧回包过期。 */
data class WordIdentity(val epoch: Long, val root: String)

/**
 * 向导后端网关：生产实现为 [WordImportRepository]，单测可注入假实现固定恢复时序。
 * 方法签名与冻结 HTTP 契约一一对应；不暴露原文字节等大对象。
 */
interface WordGateway {
    /** 身份代次流：换账号 / 换服务器时驱动状态重置。 */
    val identityEpoch: Flow<Long>

    suspend fun identity(): WordIdentity

    suspend fun fetchConfig(id: WordIdentity): WordImportConfig

    suspend fun createJob(
        id: WordIdentity,
        file: MultipartBody.Part,
        roomId: Int,
        templateId: String,
        idempotencyKey: String,
    ): WordJobCreated

    suspend fun jobDetail(id: WordIdentity, jobId: String, offset: Int, limit: Int): WordJobDetail

    /** 按键找回任务：建单键 / 提交键走同一把 `key`；查无（404）返回 null，其它错误向上抛由上层保留凭据重试。 */
    suspend fun findJobByKey(
        id: WordIdentity,
        key: String,
    ): WordJobDetail?

    suspend fun source(id: WordIdentity, jobId: String, sourceId: String): WordSource

    suspend fun patchFact(
        id: WordIdentity,
        jobId: String,
        factId: String,
        body: WordFactPatchBody,
    ): WordFactPatchAck

    suspend fun regenerate(
        id: WordIdentity,
        jobId: String,
        itemId: String,
        body: WordRegenBody,
    ): WordRegenAck

    suspend fun commit(
        id: WordIdentity,
        jobId: String,
        body: WordCommitBody,
    ): WordCommitResult

    suspend fun cancel(id: WordIdentity, jobId: String)

    /** 试听复用既有 TTS 接口；是否允许直调由上层费用门槛把关。 */
    suspend fun synthesizePreview(id: WordIdentity, text: String): SynthesizeResponse
}

@Singleton
class WordImportRepository @Inject constructor(
    retrofit: Retrofit,
    private val tts: AiliveApi,
    private val store: TokenStore,
) : WordGateway {
    private val api: WordImportApi = retrofit.create(WordImportApi::class.java)

    override val identityEpoch: Flow<Long> = store.identityEpoch

    override suspend fun identity(): WordIdentity {
        val snapshot = store.snapshot()
        return WordIdentity(snapshot.identityEpoch, snapshot.root)
    }

    private fun tag(id: WordIdentity) = IdentityTag(id.epoch)

    override suspend fun fetchConfig(id: WordIdentity): WordImportConfig = api.wordConfig(tag(id))

    override suspend fun createJob(
        id: WordIdentity,
        file: MultipartBody.Part,
        roomId: Int,
        templateId: String,
        idempotencyKey: String,
    ): WordJobCreated = api.createJob(
        file,
        roomId.toString().toRequestBody(okhttp3.MultipartBody.FORM),
        templateId.toRequestBody(okhttp3.MultipartBody.FORM),
        idempotencyKey.toRequestBody(okhttp3.MultipartBody.FORM),
        tag(id),
    )

    override suspend fun jobDetail(
        id: WordIdentity,
        jobId: String,
        offset: Int,
        limit: Int,
    ): WordJobDetail = api.jobDetail(jobId, offset, limit, tag(id))

    override suspend fun findJobByKey(
        id: WordIdentity,
        key: String,
    ): WordJobDetail? = try {
        api.jobByKey(key, tag(id))
    } catch (e: HttpException) {
        if (e.code() == 404) null else throw e
    }

    override suspend fun source(id: WordIdentity, jobId: String, sourceId: String): WordSource =
        api.source(jobId, sourceId, tag(id))

    override suspend fun patchFact(
        id: WordIdentity,
        jobId: String,
        factId: String,
        body: WordFactPatchBody,
    ): WordFactPatchAck = api.patchFact(jobId, factId, body, tag(id))

    override suspend fun regenerate(
        id: WordIdentity,
        jobId: String,
        itemId: String,
        body: WordRegenBody,
    ): WordRegenAck = api.regenerateItem(jobId, itemId, body, tag(id))

    override suspend fun commit(
        id: WordIdentity,
        jobId: String,
        body: WordCommitBody,
    ): WordCommitResult = api.commit(jobId, body, tag(id))

    override suspend fun cancel(id: WordIdentity, jobId: String) {
        api.cancelJob(jobId, tag(id))
    }

    /** 试听复用既有 TTS 接口，点击才触发；不新增 TTS 服务。 */
    override suspend fun synthesizePreview(id: WordIdentity, text: String): SynthesizeResponse =
        tts.synthesize(text, null, tag(id))
}
