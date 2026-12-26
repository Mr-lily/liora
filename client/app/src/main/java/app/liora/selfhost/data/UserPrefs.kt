package app.liora.selfhost.data

import android.content.Context
import app.liora.selfhost.live.PlaybackCheckpointLedger
import app.liora.selfhost.ui.screen.DraftCodec
import app.liora.selfhost.ui.screen.LocalTaskDraft
import dagger.hilt.android.qualifiers.ApplicationContext
import javax.inject.Inject
import javax.inject.Singleton

/**
 * 本机界面偏好：首页上次选中、待播任务、最近使用顺序与本地草稿。
 * 独立于认证 DataStore，不保存令牌或口令；身份切换/换服务器时由 TokenStore 调用 clearIdentityState()。
 */
@Singleton
class UserPrefs @Inject constructor(@ApplicationContext context: Context) {
    private val prefs = context.getSharedPreferences("ailive_ui_prefs", Context.MODE_PRIVATE)

    fun selectedTaskId(): Int? = readId(KEY_SELECTED)

    fun setSelectedTaskId(id: Int?) {
        prefs.edit().apply {
            if (id == null) remove(KEY_SELECTED) else putInt(KEY_SELECTED, id)
        }.apply()
    }

    fun preparedTaskId(): Int? = readId(KEY_PREPARED)

    fun setPreparedTaskId(id: Int?) {
        prefs.edit().apply {
            if (id == null) remove(KEY_PREPARED) else putInt(KEY_PREPARED, id)
        }.apply()
    }

    fun recentTaskIds(): List<Int> =
        prefs.getString(KEY_RECENT, null)
            .orEmpty()
            .split(',')
            .mapNotNull { it.trim().toIntOrNull() }

    fun setRecentTaskIds(ids: List<Int>) {
        prefs.edit().putString(KEY_RECENT, ids.joinToString(",")).apply()
    }

    fun drafts(): List<LocalTaskDraft> = DraftCodec.decode(prefs.getString(KEY_DRAFTS, null))

    fun setDrafts(drafts: List<LocalTaskDraft>, immediate: Boolean = false): Boolean {
        val editor = prefs.edit().putString(KEY_DRAFTS, DraftCodec.encode(drafts))
        return if (immediate) editor.commit() else { editor.apply(); true }
    }

    internal val playbackMarkers = PlaybackCheckpointLedger(
        read = { prefs.getString(KEY_PLAYBACK, null) },
        write = { raw ->
            prefs.edit().apply {
                if (raw == null) remove(KEY_PLAYBACK) else putString(KEY_PLAYBACK, raw)
            }.apply()
        },
    )

    /** 退出登录、切换身份修订号或更换服务器地址时清空账号相关界面状态。 */
    fun clearIdentityState() {
        prefs.edit()
            .remove(KEY_SELECTED)
            .remove(KEY_PREPARED)
            .remove(KEY_RECENT)
            .remove(KEY_DRAFTS)
            .remove(KEY_PLAYBACK)
            .commit()
    }

    private fun readId(key: String): Int? =
        if (prefs.contains(key)) prefs.getInt(key, 0).takeIf { it > 0 } else null

    private companion object {
        const val KEY_SELECTED = "selected_task_id"
        const val KEY_PREPARED = "prepared_task_id"
        const val KEY_RECENT = "recent_task_ids"
        const val KEY_DRAFTS = "local_task_drafts"
        const val KEY_PLAYBACK = "playback_recovery_marker"
    }
}