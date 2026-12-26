package app.liora.selfhost.data

import android.content.Context
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.longPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import app.liora.selfhost.BuildConfig
import app.liora.selfhost.network.ServerUrls
import dagger.hilt.android.qualifiers.ApplicationContext
import androidx.datastore.preferences.core.Preferences
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import javax.inject.Inject
import javax.inject.Singleton

private val Context.dataStore by preferencesDataStore(name = "ailive_prefs")

/**
 * 一次 DataStore 读取得到的一致快照：身份修订号、规范化根地址与令牌。
 * 不使用 data class 默认 toString，避免日志打印真实令牌。
 */
class AuthSnapshot(
    val identityEpoch: Long,
    val root: String,
    val token: String?,
    /** 当前存储的登录手机号，仅用于同服务器同账号恢复本机未确认的采集取消队列。 */
    val phone: String? = null,
) {
    override fun toString(): String =
        "AuthSnapshot(identityEpoch=$identityEpoch, root=$root, token=${if (token.isNullOrBlank()) "none" else "hidden"})"
}

/** 只读身份来源：正式实现为 [TokenStore]，单元测试可注入假实现来固定恢复时序。 */
interface CollectorAuthSource {
    suspend fun snapshot(): AuthSnapshot
}

/** 本地持久化：令牌、规范化根地址与身份修订号。 */
@Singleton
class TokenStore @Inject constructor(
    @ApplicationContext ctx: Context,
    private val userPrefs: UserPrefs,
) : CollectorAuthSource {
    private val ds = ctx.dataStore
    // 自动重登只尝试一次，防止服务端持续拒绝新令牌时反复请求。
    private val autoLogin = AutoLoginGuard()
    fun claimAutomaticLogin() = autoLogin.claim()
    fun allowAutomaticLogin() = autoLogin.reset()

    suspend fun pauseAutomaticLogin(epoch: Long) {
        ds.edit { if ((it[KEY_EPOCH] ?: 0L) == epoch) it[KEY_MANUAL] = 1L }
    }
    private val processId = java.util.UUID.randomUUID().toString()
    val rejectedEpoch = MutableStateFlow<Long?>(null)
    var expiredEpoch: Long? = null
        private set

    // 旧版没有进程标记，升级后沿用既有登录，直到退出或令牌失效。
    private fun activeToken(p: Preferences) = p[KEY_TOKEN]?.takeIf {
        it.isNotBlank() && sessionAvailable(p[KEY_PROCESS], processId)
    }

    val gate = ds.data.map { (it[KEY_EPOCH] ?: 0L) to (activeToken(it) != null) }

    suspend fun remembered(root: String): SavedLogin? = withContext(Dispatchers.IO) {
        val prefs = ds.data.first()
        val encoded = prefs[KEY_LOGIN] ?: return@withContext null
        val saved = LoginVault.decrypt(root, encoded)
        if (prefs[KEY_MANUAL] == null) saved else SavedLogin(saved.phone, saved.password, false)
    }

    suspend fun forgetLogin(epoch: Long) {
        ds.edit { if ((it[KEY_EPOCH] ?: 0L) == epoch) it.remove(KEY_LOGIN) }
    }

    suspend fun expire(epoch: Long) {
        ds.edit {
            if ((it[KEY_EPOCH] ?: 0L) != epoch || activeToken(it) == null) return@edit
            it.remove(KEY_TOKEN)
            it.remove(KEY_PROCESS)
            it[KEY_EPOCH] = epoch + 1
            expiredEpoch = epoch + 1
        }
    }

    /** 保存新令牌即进入新身份；返回保存后的完整快照（含新代次），供登录后恢复待取消队列精确核对。 */
    suspend fun saveToken(token: String, phone: String, expected: AuthSnapshot, saved: SavedLogin?): AuthSnapshot {
        require(token.isNotBlank())
        val encoded = saved?.let { withContext(Dispatchers.IO) { LoginVault.encrypt(expected.root, it) } }
        val prefs = ds.edit {
            check((it[KEY_EPOCH] ?: 0L) == expected.identityEpoch &&
                ServerUrls.effectiveRoot(it[KEY_BASE_URL], BuildConfig.API_BASE_URL) == expected.root)
            if (expected.phone != null && expected.phone != phone.trim()) userPrefs.clearIdentityState()
            if (encoded == null) it.remove(KEY_LOGIN) else it[KEY_LOGIN] = encoded
            if (saved?.automatic == true) it.remove(KEY_PROCESS) else it[KEY_PROCESS] = processId
            it.remove(KEY_MANUAL)
            it[KEY_TOKEN] = token
            it[KEY_PHONE] = phone.trim()
            it[KEY_EPOCH] = (it[KEY_EPOCH] ?: 0L) + 1L
        }
        // 覆盖升级或未经 logout 直接重登时，清掉可能残留的旧待播标记。
        userPrefs.setPreparedTaskId(null)
        return AuthSnapshot(
            identityEpoch = prefs[KEY_EPOCH] ?: 0L,
            root = ServerUrls.effectiveRoot(prefs[KEY_BASE_URL], BuildConfig.API_BASE_URL),
            token = activeToken(prefs),
            phone = prefs[KEY_PHONE]?.takeIf { it.isNotBlank() },
        )
    }

    /**
     * 换服务器地址：仅当地址规范化成功且与当前根地址不同时才切换身份，
     * 原子写入新地址、清除旧令牌与手机号并递增修订号。非法地址不会使当前会话失效。
     */
    suspend fun replaceServer(url: String): Boolean {
        val normalized = ServerUrls.root(url)
        var changed = false
        ds.edit { prefs ->
            val current = ServerUrls.effectiveRoot(prefs[KEY_BASE_URL], BuildConfig.API_BASE_URL)
            if (current == normalized) {
                // 首装默认地址（或补写末尾斜杠）：同址只落盘规范化地址，不触发身份重置。
                prefs[KEY_BASE_URL] = normalized
            } else {
                val hadIdentity = !prefs[KEY_TOKEN].isNullOrBlank() || !prefs[KEY_PHONE].isNullOrBlank()
                prefs[KEY_BASE_URL] = normalized
                prefs.remove(KEY_TOKEN)
                prefs.remove(KEY_PHONE)
                prefs.remove(KEY_LOGIN)
                prefs.remove(KEY_PROCESS)
                prefs.remove(KEY_MANUAL)
                // 未登录时换服没有旧身份可作废，不递增修订号，避免登录页反馈写回旧页面。
                if (hadIdentity) prefs[KEY_EPOCH] = (prefs[KEY_EPOCH] ?: 0L) + 1L
                changed = true
            }
        }
        if (changed) userPrefs.clearIdentityState()
        return changed
    }

    /** 兼容旧调用；请优先使用 replaceServer。 */
    suspend fun saveBaseUrl(url: String) {
        replaceServer(url)
    }

    override suspend fun snapshot(): AuthSnapshot {
        val prefs = ds.data.first()
        val root = ServerUrls.effectiveRoot(prefs[KEY_BASE_URL], BuildConfig.API_BASE_URL)
        return AuthSnapshot(
            identityEpoch = prefs[KEY_EPOCH] ?: 0L,
            root = root,
            token = activeToken(prefs),
            phone = prefs[KEY_PHONE]?.takeIf { it.isNotBlank() },
        )
    }

    /** 退出登录：清令牌与手机号并递增身份修订号，保留已配置的服务器地址。 */
    suspend fun logout() {
        ds.edit {
            it.remove(KEY_TOKEN)
            it.remove(KEY_PHONE)
            it.remove(KEY_PROCESS)
            it[KEY_MANUAL] = 1L
            it[KEY_EPOCH] = (it[KEY_EPOCH] ?: 0L) + 1L
        }
        userPrefs.clearIdentityState()
    }

    val identityEpoch: Flow<Long> = ds.data.map { it[KEY_EPOCH] ?: 0L }
    val token: Flow<String?> = ds.data.map { activeToken(it) }
    val phone: Flow<String?> = ds.data.map { it[KEY_PHONE]?.takeIf { v -> v.isNotBlank() } }
    val baseUrl: Flow<String?> = ds.data.map { ServerUrls.rootOrNull(it[KEY_BASE_URL]) }

    suspend fun getToken(): String? = snapshot().token

    suspend fun getBaseUrl(): String? =
        ServerUrls.rootOrNull(ds.data.first()[KEY_BASE_URL])

    /** 实际生效根地址（未保存或保存值无效时回退构建默认值）。 */
    suspend fun effectiveBaseUrl(): String =
        ServerUrls.effectiveRoot(ds.data.first()[KEY_BASE_URL], BuildConfig.API_BASE_URL)

    suspend fun clear() = logout()

    companion object {
        private val KEY_LOGIN = stringPreferencesKey("encrypted_login_v1")
        private val KEY_PROCESS = stringPreferencesKey("login_process")
        private val KEY_MANUAL = longPreferencesKey("manual_logout")
        private val KEY_TOKEN = stringPreferencesKey("access_token")
        private val KEY_BASE_URL = stringPreferencesKey("base_url")
        private val KEY_EPOCH = longPreferencesKey("identity_epoch")
        private val KEY_PHONE = stringPreferencesKey("account_phone")
    }
}
