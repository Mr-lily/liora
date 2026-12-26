package app.liora.selfhost.data

import android.content.Context
import dagger.hilt.android.qualifiers.ApplicationContext
import java.security.MessageDigest
import javax.inject.Inject
import javax.inject.Singleton

enum class VoiceCloneClaim { SAVED, EXISTS, FAILED }

interface VoiceCloneJournal {
    fun pending(owner: String): String?
    fun claim(owner: String, attempt: String): VoiceCloneClaim
    fun clear(owner: String, attempt: String): Boolean
}

internal fun voiceCloneOwner(snapshot: AuthSnapshot): String? {
    val phone = snapshot.phone?.takeIf { it.isNotBlank() } ?: return null
    if (snapshot.token.isNullOrBlank()) return null
    return MessageDigest.getInstance("SHA-256")
        .digest((snapshot.root + "\n" + phone).toByteArray(Charsets.UTF_8))
        .joinToString("") { "%02x".format(it.toInt() and 255) }
}

/** 同账号同服务器只保存未确认标记，不保存名称、文件/URI、录音或令牌。 */
@Singleton
class VoiceCloneReceiptStore @Inject constructor(@ApplicationContext context: Context) : VoiceCloneJournal {
    private val prefs = context.getSharedPreferences("voice_clone_receipts", Context.MODE_PRIVATE)

    @Synchronized
    override fun pending(owner: String): String? = prefs.getString(owner, null)

    @Synchronized
    override fun claim(owner: String, attempt: String): VoiceCloneClaim {
        if (pending(owner) != null) return VoiceCloneClaim.EXISTS
        return if (prefs.edit().putString(owner, attempt).commit()) VoiceCloneClaim.SAVED else VoiceCloneClaim.FAILED
    }

    @Synchronized
    override fun clear(owner: String, attempt: String): Boolean {
        if (pending(owner) != attempt) return false
        return prefs.edit().remove(owner).commit()
    }
}
