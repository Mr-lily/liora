package app.liora.selfhost.wordimport

import app.liora.selfhost.network.IdentityTag
import okhttp3.MultipartBody
import okhttp3.RequestBody
import retrofit2.http.Body
import retrofit2.http.GET
import retrofit2.http.Multipart
import retrofit2.http.PATCH
import retrofit2.http.POST
import retrofit2.http.Part
import retrofit2.http.Path
import retrofit2.http.Query
import retrofit2.http.Tag

/**
 * Word 导入 V2 的冻结 HTTP 契约（前缀 `/api/v1/scripts/import/word`）。
 * 鉴权沿用既有 Bearer；身份代次通过 [IdentityTag] 绑定，换账号/换服务器后旧回包不得刷新界面。
 */
interface WordImportApi {

    @GET("/api/v1/scripts/import/word/config")
    suspend fun wordConfig(@Tag identity: IdentityTag? = null): WordImportConfig

    @Multipart
    @POST("/api/v1/scripts/import/word/jobs")
    suspend fun createJob(
        @Part file: MultipartBody.Part,
        @Part("room_id") roomId: RequestBody,
        @Part("template_id") templateId: RequestBody,
        @Part("idempotency_key") idempotencyKey: RequestBody,
        @Tag identity: IdentityTag,
    ): WordJobCreated

    @GET("/api/v1/scripts/import/word/jobs/{id}")
    suspend fun jobDetail(
        @Path("id") jobId: String,
        @Query("offset") offset: Int,
        @Query("limit") limit: Int,
        @Tag identity: IdentityTag,
    ): WordJobDetail

    /** 按键找回任务：服务端同一把 `key` 同时接受建单键 / 提交键；回包丢失 / 杀进程后不换键重传。 */
    @GET("/api/v1/scripts/import/word/jobs/by-key")
    suspend fun jobByKey(
        @Query("key") key: String,
        @Tag identity: IdentityTag,
    ): WordJobDetail

    @GET("/api/v1/scripts/import/word/jobs/{id}/sources/{source_id}")
    suspend fun source(
        @Path("id") jobId: String,
        @Path("source_id") sourceId: String,
        @Tag identity: IdentityTag,
    ): WordSource

    @PATCH("/api/v1/scripts/import/word/jobs/{id}/facts/{fact_id}")
    suspend fun patchFact(
        @Path("id") jobId: String,
        @Path("fact_id") factId: String,
        @Body body: WordFactPatchBody,
        @Tag identity: IdentityTag,
    ): WordFactPatchAck

    @POST("/api/v1/scripts/import/word/jobs/{id}/items/{item_id}/regenerate")
    suspend fun regenerateItem(
        @Path("id") jobId: String,
        @Path("item_id") itemId: String,
        @Body body: WordRegenBody,
        @Tag identity: IdentityTag,
    ): WordRegenAck

    @POST("/api/v1/scripts/import/word/jobs/{id}/commit")
    suspend fun commit(
        @Path("id") jobId: String,
        @Body body: WordCommitBody,
        @Tag identity: IdentityTag,
    ): WordCommitResult

    @POST("/api/v1/scripts/import/word/jobs/{id}/cancel")
    suspend fun cancelJob(
        @Path("id") jobId: String,
        @Tag identity: IdentityTag,
    ): Unit
}
