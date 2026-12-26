package app.liora.selfhost.wordimport

import android.content.Context

/**
 * 在途任务的本机恢复凭据：只持久化「任务号 + 建单键 + 提交键」，按账号代次 + 服务器根地址隔离。
 * **不保存原文档字节、不保存成稿正文**；进程被杀后凭任务号 / 键回服务端查详情与回执，不盲目重传。
 *
 * - [createKey]：建单幂等键，发建单请求**之前**落盘；回包丢失或杀进程后用同一把键找回任务，不换键重传。
 * - [commitKey]：提交幂等键，发提交请求**之前**落盘；提交回包丢失后凭它回查回执。
 * - [jobId]：202 回包拿到任务号后补写；回包丢失时允许为空，先只存键。
 */
internal data class WordSession(
    val jobId: String,
    val createKey: String,
    val commitKey: String = "",
)

internal interface WordSessionStore {
    /** 仅当保存时的代次与根地址和当前身份一致才返回；不一致即视为旧会话并清除。 */
    suspend fun load(identity: WordIdentity): WordSession?

    suspend fun save(identity: WordIdentity, session: WordSession)

    suspend fun clear()
}

/** SharedPreferences 实现；不引入新依赖。换账号 / 换服由身份守卫触发清除。 */
internal class SharedPreferencesWordSessionStore(context: Context) : WordSessionStore {
    private val prefs = context.getSharedPreferences("ailive_word_import_session", Context.MODE_PRIVATE)

    override suspend fun load(identity: WordIdentity): WordSession? {
        val epoch = prefs.getLong(KEY_EPOCH, -1L)
        val root = prefs.getString(KEY_ROOT, "") ?: ""
        val jobId = prefs.getString(KEY_JOB, "") ?: ""
        val createKey = prefs.getString(KEY_CREATE_KEY, "") ?: ""
        val commitKey = prefs.getString(KEY_COMMIT_KEY, "") ?: ""
        if (epoch != identity.epoch || root != identity.root ||
            (jobId.isBlank() && createKey.isBlank())
        ) {
            clear()
            return null
        }
        return WordSession(jobId, createKey, commitKey)
    }

    override suspend fun save(identity: WordIdentity, session: WordSession) {
        prefs.edit()
            .putLong(KEY_EPOCH, identity.epoch)
            .putString(KEY_ROOT, identity.root)
            .putString(KEY_JOB, session.jobId)
            .putString(KEY_CREATE_KEY, session.createKey)
            .putString(KEY_COMMIT_KEY, session.commitKey)
            .apply()
    }

    override suspend fun clear() {
        prefs.edit().clear().apply()
    }

    private companion object {
        const val KEY_EPOCH = "identity_epoch"
        const val KEY_ROOT = "identity_root"
        const val KEY_JOB = "job_id"
        const val KEY_CREATE_KEY = "create_key"
        const val KEY_COMMIT_KEY = "commit_key"
    }
}

/** 单测用内存实现：同样按身份隔离，不触碰 Android 框架。 */
internal class InMemoryWordSessionStore : WordSessionStore {
    private var session: WordSession? = null
    private var storedIdentity: WordIdentity? = null

    override suspend fun load(identity: WordIdentity): WordSession? {
        if (storedIdentity != identity) {
            session = null
            storedIdentity = null
            return null
        }
        return session
    }

    override suspend fun save(identity: WordIdentity, session: WordSession) {
        storedIdentity = identity
        this.session = session
    }

    override suspend fun clear() {
        session = null
        storedIdentity = null
    }
}
