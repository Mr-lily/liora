package app.liora.selfhost.di

import app.liora.selfhost.BuildConfig
import app.liora.selfhost.data.TokenStore
import app.liora.selfhost.network.AiliveApi
import app.liora.selfhost.network.IdentityTag
import app.liora.selfhost.network.ServerProbeTag
import app.liora.selfhost.network.ServerUrls
import dagger.Module
import dagger.Provides
import dagger.hilt.InstallIn
import dagger.hilt.components.SingletonComponent
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import okhttp3.Interceptor
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import retrofit2.Retrofit
import retrofit2.converter.kotlinx.serialization.asConverterFactory
import java.io.IOException
import java.util.concurrent.TimeUnit
import javax.inject.Singleton

/** 网络层：请求绑定身份快照，换址或换账号后旧请求不得重写到新服务器。 */
@Module
@InstallIn(SingletonComponent::class)
object NetworkModule {

    val json = Json {
        ignoreUnknownKeys = true
        explicitNulls = false
        encodeDefaults = true
    }

    @Provides
    @Singleton
    fun provideRequestInterceptor(store: TokenStore): Interceptor = Interceptor { chain ->
        val snapshot = runBlocking { store.snapshot() }
        val original = chain.request()
        val login = original.tag(app.liora.selfhost.network.LoginTarget::class.java)
        if (login != null) {
            if (login.epoch != snapshot.identityEpoch || login.root != snapshot.root) {
                throw IOException("服务器或账号已切换")
            }
            return@Interceptor chain.proceed(original.newBuilder()
                .url(ServerUrls.rewriteApi(original.url, login.root)).removeHeader("Authorization").build())
        }
        val probe = original.tag(ServerProbeTag::class.java)
        if (probe != null) {
            val probeRequest = original.newBuilder()
                .url(ServerUrls.rewriteApi(original.url, probe.targetRoot))
                .removeHeader("Authorization")
                .build()
            return@Interceptor chain.proceed(probeRequest)
        }
        val tag = original.tag(IdentityTag::class.java)
        if (tag != null && tag.epoch != snapshot.identityEpoch) {
            throw IOException("身份已切换，请重新登录")
        }
        val builder = original.newBuilder()
            .url(ServerUrls.rewriteApi(original.url, snapshot.root))
        if (!snapshot.token.isNullOrBlank()) {
            builder.header("Authorization", "Bearer ${snapshot.token}")
        } else {
            builder.removeHeader("Authorization")
        }
        chain.proceed(builder.build()).also { response ->
            if (response.code == 401 && snapshot.token != null) {
                store.rejectedEpoch.value = snapshot.identityEpoch
            }
        }
    }

    private fun Request.isVoiceCloneUpload() = method == "POST" && url.encodedPath.endsWith("/voice/clone")
    private val voiceStatusPath = Regex(".*/voice/[0-9]+/refresh$")

    /** 只延长有已知后台等待的接口，不改变其它 API 的默认预算。 */
    private fun routeTimeoutInterceptor(): Interceptor = Interceptor { chain ->
        val request = chain.request()
        val isCollectorStart = request.method == "POST" &&
            request.url.encodedPath.endsWith("/collector/start")
        if (request.isVoiceCloneUpload()) {
            // 服务端最多 12 秒音频探测，再等待音色服务（上游超时 90 秒）。
            chain.withReadTimeout(110, TimeUnit.SECONDS).withWriteTimeout(45, TimeUnit.SECONDS).proceed(request)
        } else if (request.method == "POST" && voiceStatusPath.matches(request.url.encodedPath)) {
            chain.withReadTimeout(95, TimeUnit.SECONDS).proceed(request)
        } else if (isCollectorStart) {
            chain.withReadTimeout(45, TimeUnit.SECONDS)
                .withWriteTimeout(45, TimeUnit.SECONDS)
                .withConnectTimeout(10, TimeUnit.SECONDS)
                .proceed(request)
        } else {
            chain.proceed(request)
        }
    }

    @Provides
    @Singleton
    fun provideOkHttp(requestInterceptor: Interceptor): OkHttpClient {
        val routeTimeoutInterceptor = routeTimeoutInterceptor()
        return OkHttpClient.Builder().followRedirects(false).followSslRedirects(false)
            .connectTimeout(10, TimeUnit.SECONDS)
            .readTimeout(30, TimeUnit.SECONDS)
            .addInterceptor(requestInterceptor)
            .addInterceptor(routeTimeoutInterceptor)
            .build()
    }

    @Provides
    @Singleton
    fun provideRetrofit(client: OkHttpClient): Retrofit {
        return Retrofit.Builder()
            .baseUrl(ServerUrls.apiRoot(BuildConfig.API_BASE_URL))
            .client(client)
            .addConverterFactory(json.asConverterFactory("application/json".toMediaType()))
            .build()
    }

    @Provides
    @Singleton
    fun provideApi(retrofit: Retrofit): AiliveApi = retrofit.create(AiliveApi::class.java)
}
