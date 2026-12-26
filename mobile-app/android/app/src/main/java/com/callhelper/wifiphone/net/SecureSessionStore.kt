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
)

/**
 * Stores Call_Helper session metadata & AES-256-GCM wrapped JWT (via AndroidKeyStore)
 * so an incoming FCM data-only wake-up can restore auth and reconnect SIP/WSS cleanly
 * in Deep Doze without storing plaintext bearer tokens on disk.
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

    fun saveSession(context: Context, host: String, accountCode: String, authMethod: String, jwt: String) {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, ensureWrapKey())
        val wrapped = cipher.doFinal(jwt.toByteArray(Charsets.UTF_8))
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putString(KEY_HOST, host.trim())
            .putString(KEY_ACCOUNT, accountCode.trim())
            .putString(KEY_AUTH_METHOD, authMethod)
            .putString(KEY_JWT_WRAPPED, Base64.encodeToString(wrapped, Base64.NO_WRAP))
            .putString(KEY_JWT_IV, Base64.encodeToString(cipher.iv, Base64.NO_WRAP))
            .apply()
    }

    fun loadSession(context: Context): SavedSession? {
        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val host = prefs.getString(KEY_HOST, null)?.takeIf { it.isNotBlank() } ?: return null
        val acct = prefs.getString(KEY_ACCOUNT, null)?.takeIf { it.isNotBlank() } ?: return null
        val authMethod = prefs.getString(KEY_AUTH_METHOD, "password").orEmpty()
        val wrappedB64 = prefs.getString(KEY_JWT_WRAPPED, null) ?: return null
        val ivB64 = prefs.getString(KEY_JWT_IV, null) ?: return null
        return runCatching {
            val wrapped = Base64.decode(wrappedB64, Base64.NO_WRAP)
            val iv = Base64.decode(ivB64, Base64.NO_WRAP)
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.DECRYPT_MODE, ensureWrapKey(), GCMParameterSpec(GCM_TAG_BITS, iv))
            val jwt = String(cipher.doFinal(wrapped), Charsets.UTF_8)
            SavedSession(host, acct, authMethod, jwt)
        }.getOrNull()
    }

    fun clearSession(context: Context) {
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .remove(KEY_JWT_WRAPPED)
            .remove(KEY_JWT_IV)
            .remove(KEY_ACCOUNT)
            .remove(KEY_AUTH_METHOD)
            .apply()
    }
}
