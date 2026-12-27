package com.callhelper.wifiphone.webrtc

import android.content.Context
import android.media.AudioManager
import android.util.Log
import com.callhelper.wifiphone.net.CallStatsSnapshot
import com.callhelper.wifiphone.net.SipIceServer
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.withTimeoutOrNull
import org.webrtc.AudioSource
import org.webrtc.AudioTrack
import org.webrtc.DataChannel
import org.webrtc.IceCandidate
import org.webrtc.MediaConstraints
import org.webrtc.MediaStream
import org.webrtc.PeerConnection
import org.webrtc.PeerConnectionFactory
import org.webrtc.RtpReceiver
import org.webrtc.RtpTransceiver
import org.webrtc.SdpObserver
import org.webrtc.SessionDescription
import org.webrtc.audio.JavaAudioDeviceModule

/**
 * Real DTLS-SRTP + Opus WebRTC audio engine backed by io.github.webrtc-sdk:android.
 * Gathers full SDP (wait up to 1.8s for host/srflx/relay candidates) so Asterisk
 * receives reachable wlan0 UDP candidates directly with zero trickle-ICE dependency.
 */
class WebRtcAudioEngine(private val context: Context) {

    private val audioManager = context.getSystemService(Context.AUDIO_SERVICE) as AudioManager
    private var peerConnection: PeerConnection? = null
    private var audioSource: AudioSource? = null
    private var localAudioTrack: AudioTrack? = null
    private var iceState: String = "none"

    private fun ensureAudioMode(speakerOn: Boolean) {
        audioManager.mode = AudioManager.MODE_IN_COMMUNICATION
        audioManager.isMicrophoneMute = false
        audioManager.isSpeakerphoneOn = speakerOn
    }

    fun setMuted(muted: Boolean) {
        localAudioTrack?.setEnabled(!muted)
        audioManager.isMicrophoneMute = muted
    }

    fun setSpeakerphone(enabled: Boolean) {
        audioManager.isSpeakerphoneOn = enabled
    }

    private fun buildIceServers(list: List<SipIceServer>): List<PeerConnection.IceServer> {
        val out = mutableListOf<PeerConnection.IceServer>()
        for (s in list) {
            val builder = PeerConnection.IceServer.builder(s.urls)
            if (!s.username.isNullOrBlank()) builder.setUsername(s.username)
            if (!s.credential.isNullOrBlank()) builder.setPassword(s.credential)
            out.add(builder.createIceServer())
        }
        return out
    }

    private var lastGatheringDone: CompletableDeferred<Unit>? = null
    private var firstCandidate: CompletableDeferred<Unit>? = null
    private var gatheredCount: Int = 0

    private fun createPc(iceServers: List<SipIceServer>, onIceState: (String) -> Unit): PeerConnection {
        close()
        ensureAudioMode(speakerOn = false)
        val factory = factoryInstance ?: throw IllegalStateException("PeerConnectionFactory not initialized")

        val rtcConfig = PeerConnection.RTCConfiguration(buildIceServers(iceServers)).apply {
            sdpSemantics = PeerConnection.SdpSemantics.UNIFIED_PLAN
            bundlePolicy = PeerConnection.BundlePolicy.MAXBUNDLE
            rtcpMuxPolicy = PeerConnection.RtcpMuxPolicy.REQUIRE
            iceTransportsType = PeerConnection.IceTransportsType.ALL
            continualGatheringPolicy = PeerConnection.ContinualGatheringPolicy.GATHER_CONTINUALLY
        }

        val gatheringDone = CompletableDeferred<Unit>()
        val firstCand = CompletableDeferred<Unit>()
        lastGatheringDone = gatheringDone
        firstCandidate = firstCand
        gatheredCount = 0

        val pc = factory.createPeerConnection(rtcConfig, object : PeerConnection.Observer {
            override fun onSignalingChange(state: PeerConnection.SignalingState?) {}
            override fun onIceConnectionChange(state: PeerConnection.IceConnectionState?) {
                iceState = state?.name?.lowercase() ?: "unknown"
                Log.i(TAG, "ICE state -> $iceState")
                onIceState(iceState)
            }
            override fun onIceConnectionReceivingChange(receiving: Boolean) {}
            override fun onIceGatheringChange(state: PeerConnection.IceGatheringState?) {
                if (state == PeerConnection.IceGatheringState.COMPLETE) {
                    gatheringDone.complete(Unit)
                }
            }
            override fun onIceCandidate(candidate: IceCandidate?) {
                if (candidate != null) {
                    gatheredCount += 1
                    firstCand.complete(Unit)
                }
            }
            override fun onIceCandidatesRemoved(candidates: Array<out IceCandidate>?) {}
            override fun onAddStream(stream: MediaStream?) {}
            override fun onRemoveStream(stream: MediaStream?) {}
            override fun onDataChannel(channel: DataChannel?) {}
            override fun onRenegotiationNeeded() {}
            override fun onAddTrack(receiver: RtpReceiver?, streams: Array<out MediaStream>?) {
                Log.i(TAG, "Remote track added: ${receiver?.track()?.kind()}")
            }
            override fun onTrack(transceiver: RtpTransceiver?) {
                Log.i(TAG, "Remote transceiver track: ${transceiver?.receiver?.track()?.kind()}")
            }
        }) ?: throw IllegalStateException("Failed to create PeerConnection")

        val audioConstraints = MediaConstraints().apply {
            mandatory.add(MediaConstraints.KeyValuePair("googEchoCancellation", "true"))
            mandatory.add(MediaConstraints.KeyValuePair("googNoiseSuppression", "true"))
            mandatory.add(MediaConstraints.KeyValuePair("googAutoGainControl", "true"))
        }
        val src = factory.createAudioSource(audioConstraints)
        val track = factory.createAudioTrack("callhelper-audio", src).apply { setEnabled(true) }
        pc.addTrack(track, listOf("callhelper-stream"))

        audioSource = src
        localAudioTrack = track
        peerConnection = pc
        return pc
    }

    private suspend fun waitForIceCandidates() {
        // Wait up to 4.5s for at least one real ICE candidate (host/srflx/relay),
        // then give a short 600ms window (or until COMPLETE) so LAN host + TURN candidates are included.
        withTimeoutOrNull(4500L) { firstCandidate?.await() }
        if (lastGatheringDone?.isCompleted != true) {
            withTimeoutOrNull(600L) { lastGatheringDone?.await() }
        }
    }

    suspend fun createOfferSdp(iceServers: List<SipIceServer>, onIceState: (String) -> Unit): String {
        val pc = createPc(iceServers, onIceState)
        val offerConstraints = MediaConstraints().apply {
            mandatory.add(MediaConstraints.KeyValuePair("OfferToReceiveAudio", "true"))
            mandatory.add(MediaConstraints.KeyValuePair("OfferToReceiveVideo", "false"))
        }
        val offer = createOfferSuspend(pc, offerConstraints)
        setLocalSuspend(pc, offer)
        waitForIceCandidates()
        return pc.localDescription?.description ?: offer.description
    }

    suspend fun createAnswerSdp(
        remoteOfferSdp: String,
        iceServers: List<SipIceServer>,
        onIceState: (String) -> Unit,
    ): String {
        val pc = createPc(iceServers, onIceState)
        val remoteDesc = SessionDescription(SessionDescription.Type.OFFER, remoteOfferSdp)
        setRemoteSuspend(pc, remoteDesc)
        val answerConstraints = MediaConstraints().apply {
            mandatory.add(MediaConstraints.KeyValuePair("OfferToReceiveAudio", "true"))
            mandatory.add(MediaConstraints.KeyValuePair("OfferToReceiveVideo", "false"))
        }
        val answer = createAnswerSuspend(pc, answerConstraints)
        setLocalSuspend(pc, answer)
        waitForIceCandidates()
        val finalSdp = pc.localDescription?.description ?: answer.description
        val candLines = finalSdp.lines().filter {
            it.startsWith("a=candidate:") ||
                it.startsWith("a=setup:") ||
                it.startsWith("a=send") ||
                it.startsWith("a=recv") ||
                it.startsWith("a=inactive") ||
                it.startsWith("c=IN") ||
                it.startsWith("m=audio")
        }
        Log.i(TAG, "ANSWER_SDP_SUMMARY (cands=$gatheredCount):\n" + candLines.joinToString("\n"))
        return finalSdp
    }

    fun isActive(): Boolean = peerConnection != null

    suspend fun restartIceOffer(): String {
        val pc = peerConnection ?: throw IllegalStateException("No active PeerConnection")
        val gatheringDone = CompletableDeferred<Unit>()
        val firstCand = CompletableDeferred<Unit>()
        lastGatheringDone = gatheringDone
        firstCandidate = firstCand
        gatheredCount = 0

        pc.restartIce()
        val constraints = MediaConstraints().apply {
            mandatory.add(MediaConstraints.KeyValuePair("OfferToReceiveAudio", "true"))
            mandatory.add(MediaConstraints.KeyValuePair("OfferToReceiveVideo", "false"))
            mandatory.add(MediaConstraints.KeyValuePair("IceRestart", "true"))
        }
        val offer = createOfferSuspend(pc, constraints)
        setLocalSuspend(pc, offer)
        withTimeoutOrNull(2500L) { firstCand.await() }
        if (!gatheringDone.isCompleted) {
            withTimeoutOrNull(600L) { gatheringDone.await() }
        }
        return pc.localDescription?.description ?: offer.description
    }

    suspend fun handleRemoteReOffer(remoteOfferSdp: String): String {
        val pc = peerConnection ?: throw IllegalStateException("No active PeerConnection")
        val gatheringDone = CompletableDeferred<Unit>()
        val firstCand = CompletableDeferred<Unit>()
        lastGatheringDone = gatheringDone
        firstCandidate = firstCand
        gatheredCount = 0

        setRemoteSuspend(pc, SessionDescription(SessionDescription.Type.OFFER, remoteOfferSdp))
        val constraints = MediaConstraints().apply {
            mandatory.add(MediaConstraints.KeyValuePair("OfferToReceiveAudio", "true"))
            mandatory.add(MediaConstraints.KeyValuePair("OfferToReceiveVideo", "false"))
        }
        val answer = createAnswerSuspend(pc, constraints)
        setLocalSuspend(pc, answer)
        withTimeoutOrNull(2500L) { firstCand.await() }
        if (!gatheringDone.isCompleted) {
            withTimeoutOrNull(600L) { gatheringDone.await() }
        }
        return pc.localDescription?.description ?: answer.description
    }

    suspend fun applyRemoteAnswerSdp(remoteAnswerSdp: String) {
        val pc = peerConnection ?: return
        setRemoteSuspend(pc, SessionDescription(SessionDescription.Type.ANSWER, remoteAnswerSdp))
    }

    suspend fun readStats(): CallStatsSnapshot {
        val pc = peerConnection ?: return CallStatsSnapshot(iceState = iceState)
        val def = CompletableDeferred<CallStatsSnapshot>()
        pc.getStats { report ->
            var txP = 0L
            var rxP = 0L
            var txB = 0L
            var rxB = 0L
            var lost = 0L
            var rttMs: Double? = null
            var codec = "-"
            val codecs = mutableMapOf<String, String>()
            for (s in report.statsMap.values) {
                if (s.type == "codec") {
                    val mime = s.members["mimeType"]?.toString()
                    if (!mime.isNullOrBlank()) codecs[s.id] = mime
                }
            }
            for (s in report.statsMap.values) {
                when (s.type) {
                    "outbound-rtp" -> if (s.members["kind"]?.toString() == "audio") {
                        txP += (s.members["packetsSent"] as? Number)?.toLong() ?: 0L
                        txB += (s.members["bytesSent"] as? Number)?.toLong() ?: 0L
                        val cid = s.members["codecId"]?.toString()
                        if (codec == "-" && cid != null) codec = codecs[cid] ?: "-"
                    }
                    "inbound-rtp" -> if (s.members["kind"]?.toString() == "audio") {
                        rxP += (s.members["packetsReceived"] as? Number)?.toLong() ?: 0L
                        rxB += (s.members["bytesReceived"] as? Number)?.toLong() ?: 0L
                        lost += (s.members["packetsLost"] as? Number)?.toLong() ?: 0L
                        val cid = s.members["codecId"]?.toString()
                        if (codec == "-" && cid != null) codec = codecs[cid] ?: "-"
                    }
                    "candidate-pair" -> {
                        val nominated = (s.members["nominated"] as? Boolean) == true
                        val state = s.members["state"]?.toString()
                        if (nominated && state == "succeeded") {
                            val rttSec = (s.members["currentRoundTripTime"] as? Number)?.toDouble()
                            if (rttSec != null) rttMs = Math.round(rttSec * 10000.0) / 10.0
                        }
                    }
                }
            }
            val total = rxP + lost
            val lossPct = if (total > 0) Math.round((lost.toDouble() / total) * 10000.0) / 100.0 else 0.0
            def.complete(CallStatsSnapshot(iceState, codec, rttMs, txP, rxP, txB, rxB, lossPct))
        }
        return withTimeoutOrNull(1000L) { def.await() } ?: CallStatsSnapshot(iceState = iceState)
    }

    fun close() {
        try {
            localAudioTrack?.dispose()
            audioSource?.dispose()
            peerConnection?.close()
            peerConnection?.dispose()
        } catch (e: Exception) {
            Log.w(TAG, "WebRTC close warning: ${e.message}")
        } finally {
            localAudioTrack = null
            audioSource = null
            peerConnection = null
            iceState = "closed"
            try {
                audioManager.isSpeakerphoneOn = false
                audioManager.mode = AudioManager.MODE_NORMAL
            } catch (_: Exception) {}
        }
    }

    private suspend fun createOfferSuspend(pc: PeerConnection, c: MediaConstraints): SessionDescription {
        val d = CompletableDeferred<SessionDescription>()
        pc.createOffer(object : SimpleSdpObserver() {
            override fun onCreateSuccess(sdp: SessionDescription) { d.complete(sdp) }
            override fun onCreateFailure(err: String?) { d.completeExceptionally(IllegalStateException(err ?: "createOffer failed")) }
        }, c)
        return d.await()
    }

    private suspend fun createAnswerSuspend(pc: PeerConnection, c: MediaConstraints): SessionDescription {
        val d = CompletableDeferred<SessionDescription>()
        pc.createAnswer(object : SimpleSdpObserver() {
            override fun onCreateSuccess(sdp: SessionDescription) { d.complete(sdp) }
            override fun onCreateFailure(err: String?) { d.completeExceptionally(IllegalStateException(err ?: "createAnswer failed")) }
        }, c)
        return d.await()
    }

    private suspend fun setLocalSuspend(pc: PeerConnection, sdp: SessionDescription) {
        val d = CompletableDeferred<Unit>()
        pc.setLocalDescription(object : SimpleSdpObserver() {
            override fun onSetSuccess() { d.complete(Unit) }
            override fun onSetFailure(err: String?) { d.completeExceptionally(IllegalStateException(err ?: "setLocal failed")) }
        }, sdp)
        d.await()
    }

    private suspend fun setRemoteSuspend(pc: PeerConnection, sdp: SessionDescription) {
        val d = CompletableDeferred<Unit>()
        pc.setRemoteDescription(object : SimpleSdpObserver() {
            override fun onSetSuccess() { d.complete(Unit) }
            override fun onSetFailure(err: String?) { d.completeExceptionally(IllegalStateException(err ?: "setRemote failed")) }
        }, sdp)
        d.await()
    }

    private open class SimpleSdpObserver : SdpObserver {
        override fun onCreateSuccess(sdp: SessionDescription) {}
        override fun onSetSuccess() {}
        override fun onCreateFailure(err: String?) {}
        override fun onSetFailure(err: String?) {}
    }

    companion object {
        private const val TAG = "WebRtcAudioEngine"
        @Volatile
        private var factoryInstance: PeerConnectionFactory? = null

        fun initGlobal(context: Context) {
            if (factoryInstance != null) return
            val initOpts = PeerConnectionFactory.InitializationOptions.builder(context.applicationContext)
                .setEnableInternalTracer(false)
                .createInitializationOptions()
            PeerConnectionFactory.initialize(initOpts)

            val adm = JavaAudioDeviceModule.builder(context.applicationContext)
                .setUseHardwareAcousticEchoCanceler(true)
                .setUseHardwareNoiseSuppressor(true)
                .createAudioDeviceModule()

            factoryInstance = PeerConnectionFactory.builder()
                .setAudioDeviceModule(adm)
                .createPeerConnectionFactory()
            adm.release()
            Log.i(TAG, "Initialized global PeerConnectionFactory with Opus + hardware AEC/NS")
        }
    }
}
