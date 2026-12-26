package app.liora.selfhost.data

import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import java.nio.ByteBuffer
import java.security.KeyStore
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

// 不生成包含凭据的 toString，也不写入 Compose 可恢复状态。
class SavedLogin(val phone: String, val password: String, val automatic: Boolean)

internal object LoginVault {
    private const val ALIAS = "liora.login.v1"

    @Synchronized
    private fun key(): SecretKey {
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (store.getKey(ALIAS, null) as? SecretKey)?.let { return it }
        val spec = KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .build()
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
            .apply { init(spec) }.generateKey()
    }

    fun encrypt(root: String, login: SavedLogin, secret: SecretKey = key()): String {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, secret)
        cipher.updateAAD(root.toByteArray())
        val phone = login.phone.toByteArray()
        val password = login.password.toByteArray()
        val plain = ByteBuffer.allocate(5 + phone.size + password.size)
            .put(if (login.automatic) 1.toByte() else 0.toByte()).putInt(phone.size).put(phone).put(password).array()
        val iv = cipher.iv
        require(iv.size == 12)
        return Base64.getEncoder().encodeToString(iv + cipher.doFinal(plain))
    }

    fun decrypt(root: String, encoded: String, secret: SecretKey = key()): SavedLogin {
        val bytes = Base64.getDecoder().decode(encoded)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, secret, GCMParameterSpec(128, bytes, 0, 12))
        cipher.updateAAD(root.toByteArray())
        val plain = ByteBuffer.wrap(cipher.doFinal(bytes, 12, bytes.size - 12))
        val automatic = plain.get().toInt() == 1
        val phone = ByteArray(plain.int).also { plain.get(it) }
        val password = ByteArray(plain.remaining()).also { plain.get(it) }
        return SavedLogin(phone.decodeToString(), password.decodeToString(), automatic)
    }
}

internal fun sessionAvailable(savedProcess: String?, processId: String) =
    savedProcess == null || savedProcess == processId

internal class AutoLoginGuard {
    private val attempted = java.util.concurrent.atomic.AtomicBoolean()
    fun claim() = attempted.compareAndSet(false, true)
    fun reset() = attempted.set(false)
}
