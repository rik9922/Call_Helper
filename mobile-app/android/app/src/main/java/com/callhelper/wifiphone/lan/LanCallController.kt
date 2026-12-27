package com.callhelper.wifiphone.lan

import android.content.Context
import android.util.Log
import com.callhelper.wifiphone.webrtc.WebRtcAudioEngine
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.TimeUnit

/**
 * Gate 6 (DEF-10/11/12): Direct Offline LAN WebRTC call controller using OkHttp's
 * standard verifying TrustManager (trusting res/raw/callhelper_root_ca.pem — zero TrustAll!)
 * and WebRtcAudioEngine with iceServers=[] (host-candidate-only LAN DTLS-SRTP Opus).
 */
class LanCallController(
    private val context: Context,
    private val webrtc: WebRtcAudioEngine,
) {
    private val jsonType = "application/json; charset=utf-8".toMediaType()
    private val http = OkHttpClient.Builder()
        .connectTimeout(6, TimeUnit.SECONDS)
        .readTimeout(25, TimeUnit.SECONDS)
        .build()
    private val seenNonces = ConcurrentHashMap<String, Long>()

    suspend fun placeDirectLanCall(
        peer: LanPeer,
        localName: String,
        onIceState: (String) -> Unit,
    ): String {
        val callId = "lan-${UUID.randomUUID().toString().replace("-", "").take(12)}"
        val offerSdp = webrtc.createOfferSdp(emptyList(), onIceState)
        val signedOffer = LanCrypto.signOfferOrAnswer(context, localName, callId, offerSdp, "offer")
        Log.i(TAG, "LAN_OFFER_SIGNED callId=$callId to=${peer.peerId} fp=${signedOffer.optString("dtls_fingerprint")}")

        val url = "${peer.scheme}://${peer.ip}:${peer.port}/signal/offer"
        val req = Request.Builder()
            .url(url)
            .post(signedOffer.toString().toRequestBody(jsonType))
            .build()
        val ansRaw = http.newCall(req).execute().use { resp ->
            val raw = resp.body?.string().orEmpty()
            if (!resp.isSuccessful) throw IllegalStateException("LAN offer rejected (${resp.code}): $raw")
            raw
        }
        val ansJson = JSONObject(ansRaw)
        val trusted = PairedPeerStore.getAllKeys(context)
        val verify = LanCrypto.verifyEnvelope(ansJson, seenNonces, trusted, requirePaired = false)
        if (!verify.ok) {
            Log.w(TAG, "LAN_REJECTED_ANSWER code=${verify.code}")
            webrtc.close()
            throw SecurityException("Rejected untrusted LAN answer: ${verify.code}")
        }
        Log.i(TAG, "LAN_ANSWER_VERIFIED peerId=${ansJson.optString("peer_id")} fp=${ansJson.optString("dtls_fingerprint")}")
        webrtc.applyRemoteAnswerSdp(ansJson.getString("sdp"))
        return callId
    }

    suspend fun handleIncomingLanOffer(
        offer: JSONObject,
        localName: String,
        onIceState: (String) -> Unit,
    ): JSONObject {
        val callId = offer.getString("call_id")
        val ansSdp = webrtc.createAnswerSdp(offer.getString("sdp"), emptyList(), onIceState)
        val signedAns = LanCrypto.signOfferOrAnswer(context, localName, callId, ansSdp, "answer")
        Log.i(TAG, "LAN_ANSWER_SIGNED callId=$callId fp=${signedAns.optString("dtls_fingerprint")}")
        return signedAns
    }

    companion object {
        private const val TAG = "LanCallController"
    }
}
