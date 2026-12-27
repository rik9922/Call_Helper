package com.callhelper.wifiphone.net

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import android.util.Log
import com.google.crypto.tink.subtle.Ed25519Sign
import com.google.crypto.tink.subtle.Ed25519Verify
import java.security.KeyStore
import java.security.MessageDigest
import java.util.Arrays
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * Real RFC 8032 Ed25519 identity keypair generator & signer for SIM-less auth (zero SMS OTP).
 *
 * - Gate 4 (DEF-08): Uses Google Tink `Ed25519Sign` (Apache 2.0) so Ed25519 works identically
 *   across all supported Android versions (minSdk=26 through API 36), avoiding the API 33+
 *   Conscrypt-only JCA limitation.
 * - Wraps the raw 32-byte Ed25519 private seed at rest using an AndroidKeyStore AES-256-GCM
 *   master key (available since API 23) and zeroes plaintext bytes immediately.
 * - Computes the real SHA-256 fingerprint of the raw 32-byte Ed25519 public key.
 */
object KeystoreEd25519 {
    private const val TAG = "CallHelperEd25519"
    private const val ANDROID_KEYSTORE = "AndroidKeyStore"
    private const val WRAP_KEY_ALIAS = "callhelper_ed25519_wrap_key"
    private const val PREFS_NAME = "callhelper_ed25519_store"
    private const val KEY_PUB_RAW_B64 = "ed25519_pub_raw_b64"
    private const val KEY_PRIV_WRAPPED_B64 = "ed25519_priv_wrapped_b64"
    private const val KEY_PRIV_IV_B64 = "ed25519_priv_iv_b64"
    private const val KEY_FORMAT = "ed25519_key_format"
    private const val FORMAT_TINK_SEED32 = "tink_seed32_v1"
    private const val GCM_TAG_BITS = 128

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

    @Synchronized
    fun ensureKeyPair(context: Context): ByteArray {
        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val existingPub = prefs.getString(KEY_PUB_RAW_B64, null)
        val existingPriv = prefs.getString(KEY_PRIV_WRAPPED_B64, null)
        val existingIv = prefs.getString(KEY_PRIV_IV_B64, null)
        val existingFmt = prefs.getString(KEY_FORMAT, null)
        if (
            existingFmt == FORMAT_TINK_SEED32 &&
            !existingPub.isNullOrBlank() &&
            !existingPriv.isNullOrBlank() &&
            !existingIv.isNullOrBlank()
        ) {
            val raw = Base64.decode(existingPub, Base64.NO_WRAP)
            if (raw.size == 32) return raw
        }

        val kp = Ed25519Sign.KeyPair.newKeyPair()
        val rawPub = kp.publicKey.copyOf()
        val seedPriv = kp.privateKey.copyOf()

        val wrapKey = ensureWrapKey()
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, wrapKey)
        val iv = cipher.iv
        val wrappedPriv = try {
            cipher.doFinal(seedPriv)
        } finally {
            Arrays.fill(seedPriv, 0.toByte())
        }

        prefs.edit()
            .putString(KEY_PUB_RAW_B64, Base64.encodeToString(rawPub, Base64.NO_WRAP))
            .putString(KEY_PRIV_WRAPPED_B64, Base64.encodeToString(wrappedPriv, Base64.NO_WRAP))
            .putString(KEY_PRIV_IV_B64, Base64.encodeToString(iv, Base64.NO_WRAP))
            .putString(KEY_FORMAT, FORMAT_TINK_SEED32)
            .apply()

        val fp = formatSha256(rawPub)
        Log.i(TAG, "Generated Tink Ed25519 keypair (API 26+ safe) wrapped with AndroidKeyStore AES-256-GCM; sha256=$fp")
        return rawPub
    }

    fun publicKeyBase64(context: Context): String {
        val rawPub = ensureKeyPair(context)
        return Base64.encodeToString(rawPub, Base64.NO_WRAP)
    }

    fun signNonceBase64(context: Context, nonce: String): String =
        signBytesBase64(context, nonce.toByteArray(Charsets.UTF_8))

    fun signBytesBase64(context: Context, payload: ByteArray): String {
        ensureKeyPair(context)
        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val wrapped = Base64.decode(requireNotNull(prefs.getString(KEY_PRIV_WRAPPED_B64, null)), Base64.NO_WRAP)
        val iv = Base64.decode(requireNotNull(prefs.getString(KEY_PRIV_IV_B64, null)), Base64.NO_WRAP)

        val wrapKey = ensureWrapKey()
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, wrapKey, GCMParameterSpec(GCM_TAG_BITS, iv))
        val seed = cipher.doFinal(wrapped)
        try {
            require(seed.size == 32) { "Unexpected Ed25519 seed length: ${seed.size}" }
            val signer = Ed25519Sign(seed)
            val sig = signer.sign(payload)
            return Base64.encodeToString(sig, Base64.NO_WRAP)
        } finally {
            Arrays.fill(seed, 0.toByte())
        }
    }

    fun verifyEd25519(pubKeyB64: String, payload: ByteArray, signatureB64: String): Boolean = runCatching {
        val pubRaw = Base64.decode(pubKeyB64, Base64.NO_WRAP)
        val sigRaw = Base64.decode(signatureB64, Base64.NO_WRAP)
        if (pubRaw.size != 32 || sigRaw.size != 64) return false
        Ed25519Verify(pubRaw).verify(sigRaw, payload)
        true
    }.getOrDefault(false)

    fun peerIdHex16(context: Context): String {
        val rawPub = ensureKeyPair(context)
        return MessageDigest.getInstance("SHA-256").digest(rawPub)
            .joinToString("") { "%02x".format(it) }
            .take(16)
    }

    fun sha256Fingerprint(context: Context): String {
        val rawPub = ensureKeyPair(context)
        val fp = formatSha256(rawPub)
        Log.i(TAG, "Ed25519 pubkey sha256=$fp (32 bytes)")
        return fp
    }

    private fun formatSha256(rawPub: ByteArray): String {
        val digest = MessageDigest.getInstance("SHA-256").digest(rawPub)
        return digest.take(16).joinToString(":") { "%02x".format(it) }
    }
}
