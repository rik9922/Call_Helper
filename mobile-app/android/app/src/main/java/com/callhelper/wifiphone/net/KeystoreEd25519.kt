package com.callhelper.wifiphone.net

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import android.util.Log
import java.security.KeyFactory
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.MessageDigest
import java.security.Signature
import java.security.spec.PKCS8EncodedKeySpec
import java.util.Arrays
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * Real Ed25519 identity keypair generator & signer for SIM-less auth (zero SMS OTP).
 *
 * - Generates a real Ed25519 keypair via JCA (native in Android 14 / API 34 Conscrypt).
 * - Encrypts (wraps) the PKCS#8 Ed25519 private key at rest using an AndroidKeyStore
 *   AES-256-GCM master key (never stored in plaintext).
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
    private const val GCM_TAG_BITS = 128

    // RFC 8410 SubjectPublicKeyInfo prefix for raw 32-byte Ed25519 public key (12 bytes)
    private val ED25519_SPKI_PREFIX = byteArrayOf(
        0x30, 0x2a, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x03, 0x21, 0x00
    )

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

    private fun extractRawPublicKey(spkiBytes: ByteArray): ByteArray {
        require(spkiBytes.size == 44) { "Unexpected Ed25519 SPKI length: ${spkiBytes.size}" }
        val prefix = spkiBytes.copyOfRange(0, 12)
        require(prefix.contentEquals(ED25519_SPKI_PREFIX)) { "Unexpected Ed25519 SPKI prefix" }
        return spkiBytes.copyOfRange(12, 44)
    }

    @Synchronized
    fun ensureKeyPair(context: Context): ByteArray {
        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val existingPub = prefs.getString(KEY_PUB_RAW_B64, null)
        val existingPriv = prefs.getString(KEY_PRIV_WRAPPED_B64, null)
        val existingIv = prefs.getString(KEY_PRIV_IV_B64, null)
        if (!existingPub.isNullOrBlank() && !existingPriv.isNullOrBlank() && !existingIv.isNullOrBlank()) {
            val raw = Base64.decode(existingPub, Base64.NO_WRAP)
            if (raw.size == 32) return raw
        }

        val kpg = KeyPairGenerator.getInstance("Ed25519")
        val kp = kpg.generateKeyPair()
        val rawPub = extractRawPublicKey(kp.public.encoded)
        val pkcs8Priv = kp.private.encoded

        val wrapKey = ensureWrapKey()
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, wrapKey)
        val iv = cipher.iv
        val wrappedPriv = try {
            cipher.doFinal(pkcs8Priv)
        } finally {
            Arrays.fill(pkcs8Priv, 0.toByte())
        }

        prefs.edit()
            .putString(KEY_PUB_RAW_B64, Base64.encodeToString(rawPub, Base64.NO_WRAP))
            .putString(KEY_PRIV_WRAPPED_B64, Base64.encodeToString(wrappedPriv, Base64.NO_WRAP))
            .putString(KEY_PRIV_IV_B64, Base64.encodeToString(iv, Base64.NO_WRAP))
            .apply()

        val fp = formatSha256(rawPub)
        Log.i(TAG, "Generated real Ed25519 keypair wrapped with AndroidKeyStore AES-256-GCM; sha256=$fp")
        return rawPub
    }

    fun publicKeyBase64(context: Context): String {
        val rawPub = ensureKeyPair(context)
        return Base64.encodeToString(rawPub, Base64.NO_WRAP)
    }

    fun signNonceBase64(context: Context, nonce: String): String {
        ensureKeyPair(context)
        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val wrapped = Base64.decode(requireNotNull(prefs.getString(KEY_PRIV_WRAPPED_B64, null)), Base64.NO_WRAP)
        val iv = Base64.decode(requireNotNull(prefs.getString(KEY_PRIV_IV_B64, null)), Base64.NO_WRAP)

        val wrapKey = ensureWrapKey()
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, wrapKey, GCMParameterSpec(GCM_TAG_BITS, iv))
        val pkcs8 = cipher.doFinal(wrapped)
        try {
            val privKey = KeyFactory.getInstance("Ed25519").generatePrivate(PKCS8EncodedKeySpec(pkcs8))
            val signer = Signature.getInstance("Ed25519")
            signer.initSign(privKey)
            signer.update(nonce.toByteArray(Charsets.UTF_8))
            val sig = signer.sign()
            return Base64.encodeToString(sig, Base64.NO_WRAP)
        } finally {
            Arrays.fill(pkcs8, 0.toByte())
        }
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
