package app.liora.selfhost.network

import app.liora.selfhost.data.AutoLoginGuard
import app.liora.selfhost.data.LoginVault
import app.liora.selfhost.data.SavedLogin
import app.liora.selfhost.data.sessionAvailable
import java.security.GeneralSecurityException
import javax.crypto.KeyGenerator
import org.junit.Assert.*
import org.junit.Test

class LoginBehaviorTest {
    @Test fun distinguishCredentialsFromSession() {
        assertTrue(loginErrorMessage(401, null).contains("手机号或密码错误"))
        assertTrue(httpErrorMessage(401, null, "").contains("已过期"))
        assertTrue(loginErrorMessage(403, """{"detail":"账号已被禁用"}""").contains("禁用"))
        assertTrue(loginErrorMessage(429, """{"detail":"登录失败次数过多，请 25 秒后再试"}""").contains("25 秒"))
        assertFalse(loginErrorMessage(429, """{"detail":"敏感内容"}""").contains("敏感内容"))
        assertTrue(loginErrorMessage(404, null).contains("地址"))
    }

    @Test fun savedLoginBoundToServerAndKey() {
        val generator = KeyGenerator.getInstance("AES").apply { init(256) }
        val key = generator.generateKey()
        val login = SavedLogin("00000003000", " 密码:abc ", true)
        val root = "https://example.test/"
        val encoded = LoginVault.encrypt(root, login, key)
        assertNotEquals(encoded, LoginVault.encrypt(root, login, key))
        val restored = LoginVault.decrypt(root, encoded, key)
        assertEquals(login.phone, restored.phone)
        assertEquals(login.password, restored.password)
        assertTrue(restored.automatic)
        assertThrows(GeneralSecurityException::class.java) { LoginVault.decrypt("https://other.test/", encoded, key) }
        assertThrows(GeneralSecurityException::class.java) { LoginVault.decrypt(root, encoded, generator.generateKey()) }
        assertFalse(LoginRequest(login.phone, login.password).toString().contains(login.password))
    }

    @Test fun processScopedSessionAndRetryLimit() {
        assertTrue(sessionAvailable(null, "next"))
        assertTrue(sessionAvailable("same", "same"))
        assertFalse(sessionAvailable("previous", "next"))
        val guard = AutoLoginGuard()
        assertTrue(guard.claim())
        assertFalse(guard.claim())
        guard.reset()
        assertTrue(guard.claim())
    }
}
