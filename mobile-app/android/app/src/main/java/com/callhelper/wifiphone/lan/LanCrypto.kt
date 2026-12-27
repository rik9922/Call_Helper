package com.callhelper.wifiphone.lan

import android.content.Context
import android.net.Uri
import android.util.Base64
import com.callhelper.wifiphone.net.KeystoreEd25519
import org.json.JSONObject
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.concurrent.ConcurrentHashMap

data class LanPeer(
    val peerId: String,
    val name: String,
    val ip: String,
    val port: Int,
    val scheme: String,
    val pubkeyB64: String,
    val source: String,
    val lastSeenMs: Long,
)

data class VerifyResult(
    val ok: Boolean,
    val code: String,
)

/**
 * Gate 6 (DEF-12): Shared Ed25519 + DTLS fingerprint canonical signing & verification
 * matching offline-lan/lan_peer.py byte-for-byte.
 */
object LanCrypto {
    const val BEACON_PROTO = "callhelper-offline-lan-v3"
    const val MAX_CLOCK_SKEW_SEC = 30L
    const val NONCE_TTL_SEC = 120L
    private val rng = SecureRandom()
    private val fpRegex = Regex("""^a=fingerprint:sha-256\s+([0-9A-Fa-f:]+)\s*$""", RegexOption.MULTILINE)

    fun extractDtlsFingerprint(sdp: String): String? =
        fpRegex.find(sdp)?.groupValues?.get(1)?.uppercase()

    fun peerIdFromPub(pubkeyB64: String): String? = runCatching {
        val raw = Base64.decode(pubkeyB64, Base64.NO_WRAP)
        if (raw.size != 32) return null
        MessageDigest.getInstance("SHA-256").digest(raw)
            .joinToString("") { "%02x".format(it) }
            .take(16)
    }.getOrNull()

    private fun jsonEscape(value: String): String =
        JSONObject.quote(value).replace("\\/", "/")

    /** Sorted compact JSON matching Python json.dumps(..., sort_keys=True, separators=(",", ":")). */
    fun canonicalPayloadBytes(
        callId: String,
        peerId: String,
        pubkeyB64: String,
        dtlsFp: String,
        nonce: String,
        ts: Long,
    ): ByteArray {
        val s = """{"call_id":${jsonEscape(callId)},"dtls_fingerprint":${jsonEscape(dtlsFp.uppercase())},"nonce":${jsonEscape(nonce)},"peer_id":${jsonEscape(peerId)},"pubkey_b64":${jsonEscape(pubkeyB64)},"ts":$ts}"""
        return s.toByteArray(Charsets.UTF_8)
    }

    fun canonicalBeaconBytes(
        peerId: String,
        name: String,
        ip: String,
        port: Int,
        scheme: String,
        pubkeyB64: String,
        ts: Long,
    ): ByteArray {
        val s = """{"ip":${jsonEscape(ip)},"name":${jsonEscape(name)},"peer_id":${jsonEscape(peerId)},"port":$port,"pubkey_b64":${jsonEscape(pubkeyB64)},"scheme":${jsonEscape(scheme)},"ts":$ts}"""
        return s.toByteArray(Charsets.UTF_8)
    }

    fun randomNonce(): String {
        val b = ByteArray(16)
        rng.nextBytes(b)
        return Base64.encodeToString(b, Base64.URL_SAFE or Base64.NO_WRAP or Base64.NO_PADDING)
    }

    fun signOfferOrAnswer(
        context: Context,
        displayName: String,
        callId: String,
        sdp: String,
        type: String = "offer",
    ): JSONObject {
        val fp = extractDtlsFingerprint(sdp)
            ?: throw IllegalArgumentException("SDP missing a=fingerprint:sha-256")
        val pubB64 = KeystoreEd25519.publicKeyBase64(context)
        val peerId = KeystoreEd25519.peerIdHex16(context)
        val nonce = randomNonce()
        val ts = System.currentTimeMillis() / 1000L
        val payload = canonicalPayloadBytes(callId, peerId, pubB64, fp, nonce, ts)
        val sigB64 = KeystoreEd25519.signBytesBase64(context, payload)
        return JSONObject()
            .put("type", type)
            .put("call_id", callId)
            .put("peer_id", peerId)
            .put("from_peer_id", peerId)
            .put("name", displayName)
            .put("from_name", displayName)
            .put("pubkey_b64", pubB64)
            .put("dtls_fingerprint", fp)
            .put("nonce", nonce)
            .put("ts", ts)
            .put("signature_b64", sigB64)
            .put("sdp", sdp)
            .put("ice_mode", "host-only-offline")
    }

    fun verifyEnvelope(
        env: JSONObject,
        seenNonces: ConcurrentHashMap<String, Long>,
        trustedPeers: Map<String, String>,
        requirePaired: Boolean = false,
    ): VerifyResult {
        val required = listOf("call_id", "peer_id", "pubkey_b64", "dtls_fingerprint", "nonce", "signature_b64", "sdp")
        if (required.any { env.optString(it).isBlank() } || !env.has("ts")) {
            return VerifyResult(false, "MISSING_OR_INVALID_SIGNATURE")
        }
        val now = System.currentTimeMillis() / 1000L
        val ts = runCatching { env.getLong("ts") }.getOrElse { return VerifyResult(false, "STALE_TIMESTAMP") }
        if (kotlin.math.abs(now - ts) > MAX_CLOCK_SKEW_SEC) {
            return VerifyResult(false, "STALE_TIMESTAMP")
        }
        val nonce = env.getString("nonce")
        val cutoff = now - NONCE_TTL_SEC
        seenNonces.entries.removeIf { it.value < cutoff }
        if (seenNonces.containsKey(nonce)) {
            return VerifyResult(false, "NONCE_REPLAY")
        }

        val callId = env.getString("call_id")
        val peerId = env.getString("peer_id")
        val pubB64 = env.getString("pubkey_b64")
        val envFp = env.getString("dtls_fingerprint").uppercase()
        val sigB64 = env.getString("signature_b64")
        val sdp = env.getString("sdp")

        val derivedId = peerIdFromPub(pubB64) ?: return VerifyResult(false, "PEER_ID_PUBKEY_MISMATCH")
        if (derivedId != peerId) return VerifyResult(false, "PEER_ID_PUBKEY_MISMATCH")

        val sdpFp = extractDtlsFingerprint(sdp) ?: return VerifyResult(false, "DTLS_FINGERPRINT_MISMATCH")
        if (sdpFp != envFp) return VerifyResult(false, "DTLS_FINGERPRINT_MISMATCH")

        val payload = canonicalPayloadBytes(callId, peerId, pubB64, sdpFp, nonce, ts)
        if (!KeystoreEd25519.verifyEd25519(pubB64, payload, sigB64)) {
            return VerifyResult(false, "MISSING_OR_INVALID_SIGNATURE")
        }

        val pinned = trustedPeers[peerId]
        if (pinned != null && pinned != pubB64) return VerifyResult(false, "KEY_MISMATCH")
        if (requirePaired && pinned == null) return VerifyResult(false, "UNPAIRED_PEER")

        seenNonces[nonce] = now
        return VerifyResult(true, "OK")
    }

    fun buildPairingUri(
        peerId: String,
        pubkeyB64: String,
        name: String,
        ip: String,
        port: Int,
        scheme: String = "http",
    ): String = Uri.Builder()
        .scheme("callhelper-lan")
        .authority("pair")
        .appendQueryParameter("peer_id", peerId)
        .appendQueryParameter("pubkey", pubkeyB64)
        .appendQueryParameter("name", name)
        .appendQueryParameter("ip", ip)
        .appendQueryParameter("port", port.toString())
        .appendQueryParameter("scheme", scheme)
        .build()
        .toString()

    fun parsePairingUri(raw: String): LanPeer? = runCatching {
        val u = Uri.parse(raw.trim())
        if (u.scheme != "callhelper-lan" || u.host != "pair") return null
        val peerId = u.getQueryParameter("peer_id")?.takeIf { it.isNotBlank() } ?: return null
        val pub = u.getQueryParameter("pubkey")?.takeIf { it.isNotBlank() } ?: return null
        if (peerIdFromPub(pub) != peerId) return null
        LanPeer(
            peerId = peerId,
            name = u.getQueryParameter("name")?.takeIf { it.isNotBlank() } ?: peerId,
            ip = u.getQueryParameter("ip").orEmpty(),
            port = u.getQueryParameter("port")?.toIntOrNull() ?: 8765,
            scheme = u.getQueryParameter("scheme")?.takeIf { it.isNotBlank() } ?: "https",
            pubkeyB64 = pub,
            source = "paired_uri",
            lastSeenMs = System.currentTimeMillis(),
        )
    }.getOrNull()
}

object PairedPeerStore {
    private const val PREFS = "callhelper_lan_paired"

    fun pair(context: Context, peerId: String, pubkeyB64: String, name: String) {
        require(LanCrypto.peerIdFromPub(pubkeyB64) == peerId) { "peer_id/pubkey mismatch" }
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .edit()
            .putString(peerId, "$pubkeyB64|$name")
            .apply()
    }

    fun getAllKeys(context: Context): Map<String, String> {
        val sp = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val out = mutableMapOf<String, String>()
        for ((k, v) in sp.all) {
            val s = v as? String ?: continue
            val pub = s.substringBefore('|')
            if (pub.isNotBlank()) out[k] = pub
        }
        return out
    }

    fun getPeerIds(context: Context): Set<String> = getAllKeys(context).keys.toSet()
}
