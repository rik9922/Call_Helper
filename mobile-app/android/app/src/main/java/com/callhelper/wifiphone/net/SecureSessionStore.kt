package com.callhelper.wifiphone.net

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyStore
import java.util.UUID
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

data class SavedSession(
    val serverHost: String,
    val accountCode: String,
    val authMethod: String,
    val jwtToken: String,
    val refreshToken: String? = null,
)

/**
 * Stores Call_Helper session metadata & AES-256-GCM wrapped JWT + refresh token
 * (via AndroidKeyStore) so an incoming FCM data-only wake-up can restore and
 * silently refresh auth in Deep Doze (DEF-21) without plaintext tokens on disk.
 */
object SecureSessionStore {
    private const val ANDROID_KEYSTORE = "AndroidKeyStore"
    private const val WRAP_KEY_ALIAS = "callhelper_session_wrap_key"
    private const val PREFS_NAME = "callhelper_session_store"
    private const val GCM_TAG_BITS = 128

    private const val KEY_HOST = "server_host"
    private const val KEY_ACCOUNT = "account_code"
    private const val KEY_AUTH_METHOD = "auth_method"
    private const val KEY_JWT_WRAPPED = "jwt_wrapped_b64"
    private const val KEY_JWT_IV = "jwt_iv_b64"
    private const val KEY_REFRESH_WRAPPED = "refresh_wrapped_b64"
    private const val KEY_REFRESH_IV = "refresh_iv_b64"
    private const val KEY_DEVICE_ID = "device_id"
    private const val KEY_FCM_TOKEN = "fcm_token"

    private fun ensureWrapKey(): SecretKey {
        val ks = KeyStore.getInstance(ANDROID_KEYSTORE).apply { load(null) }
        val existing = ks.getKey(WRAP_KEY_ALIAS, null)
        if (existing is SecretKey) return existing

        val kg = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, ANDROID_KEYSTORE)
        val spec = KeyGenParameterSpec.Builder(
            WRAP_KEY_ALIAS,
            KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT
        )
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setKeySize(256)
            .build()
        kg.init(spec)
        return kg.generateKey()
    }

    private fun encryptString(value: String): Pair<String, String> {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, ensureWrapKey())
        val wrapped = cipher.doFinal(value.toByteArray(Charsets.UTF_8))
        return Base64.encodeToString(wrapped, Base64.NO_WRAP) to Base64.encodeToString(cipher.iv, Base64.NO_WRAP)
    }

    private fun decryptString(wrappedB64: String, ivB64: String): String {
        val wrapped = Base64.decode(wrappedB64, Base64.NO_WRAP)
        val iv = Base64.decode(ivB64, Base64.NO_WRAP)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, ensureWrapKey(), GCMParameterSpec(GCM_TAG_BITS, iv))
        return String(cipher.doFinal(wrapped), Charsets.UTF_8)
    }

    fun getOrCreateDeviceId(context: Context): String {
        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val existing = prefs.getString(KEY_DEVICE_ID, null)
        if (!existing.isNullOrBlank()) return existing
        val created = "and-${UUID.randomUUID()}"
        prefs.edit().putString(KEY_DEVICE_ID, created).apply()
        return created
    }

    fun saveFcmToken(context: Context, token: String) {
        if (token.isBlank()) return
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putString(KEY_FCM_TOKEN, token.trim())
            .apply()
    }

    fun getFcmToken(context: Context): String? =
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getString(KEY_FCM_TOKEN, null)
            ?.takeIf { it.isNotBlank() }

    fun saveSession(
        context: Context,
        host: String,
        accountCode: String,
        authMethod: String,
        jwt: String,
        refreshToken: String? = null,
    ) {
        val (jwtW, jwtIv) = encryptString(jwt)
        val editor = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putString(KEY_HOST, host.trim())
            .putString(KEY_ACCOUNT, accountCode.trim())
            .putString(KEY_AUTH_METHOD, authMethod)
            .putString(KEY_JWT_WRAPPED, jwtW)
            .putString(KEY_JWT_IV, jwtIv)
        if (!refreshToken.isNullOrBlank()) {
            val (rtW, rtIv) = encryptString(refreshToken)
            editor.putString(KEY_REFRESH_WRAPPED, rtW).putString(KEY_REFRESH_IV, rtIv)
        }
        editor.apply()
    }

    fun loadSession(context: Context): SavedSession? {
        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val host = prefs.getString(KEY_HOST, null)?.takeIf { it.isNotBlank() } ?: return null
        val acct = prefs.getString(KEY_ACCOUNT, null)?.takeIf { it.isNotBlank() } ?: return null
        val authMethod = prefs.getString(KEY_AUTH_METHOD, "password").orEmpty()
        val wrappedB64 = prefs.getString(KEY_JWT_WRAPPED, null) ?: return null
        val ivB64 = prefs.getString(KEY_JWT_IV, null) ?: return null
        val rtW = prefs.getString(KEY_REFRESH_WRAPPED, null)
        val rtIv = prefs.getString(KEY_REFRESH_IV, null)
        return runCatching {
            val jwt = decryptString(wrappedB64, ivB64)
            val rt = if (!rtW.isNullOrBlank() && !rtIv.isNullOrBlank()) runCatching { decryptString(rtW, rtIv) }.getOrNull() else null
            SavedSession(host, acct, authMethod, jwt, rt)
        }.getOrNull()
    }

    fun clearSession(context: Context) {
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .remove(KEY_JWT_WRAPPED)
            .remove(KEY_JWT_IV)
            .remove(KEY_REFRESH_WRAPPED)
            .remove(KEY_REFRESH_IV)
            .remove(KEY_ACCOUNT)
            .remove(KEY_AUTH_METHOD)
            .apply()
    }
}
