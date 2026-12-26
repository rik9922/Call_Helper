package com.callhelper.wifiphone.net

import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyStore
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey

/**
 * Android Keystore helper for protecting SIM-less device secrets at rest.
 * Zero SMS OTP, zero hardware SIM IMSI/MSISDN dependency.
 */
object KeystoreEd25519 {
    private const val ANDROID_KEYSTORE = "AndroidKeyStore"
    private const val ALIAS = "callhelper_simless_master_key"

    fun ensureDeviceMasterKey(): SecretKey {
        val ks = KeyStore.getInstance(ANDROID_KEYSTORE).apply { load(null) }
        val existing = ks.getKey(ALIAS, null)
        if (existing is SecretKey) return existing

        val kg = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, ANDROID_KEYSTORE)
        val spec = KeyGenParameterSpec.Builder(
            ALIAS,
            KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT
        )
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setKeySize(256)
            .build()
        kg.init(spec)
        return kg.generateKey()
    }

    fun deviceFingerprint(): String {
        val key = ensureDeviceMasterKey()
        return Base64.encodeToString(key.algorithm.toByteArray(), Base64.NO_WRAP).take(12)
    }
}
