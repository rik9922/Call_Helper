package com.callhelper.wifiphone.net

import com.callhelper.wifiphone.lan.LanPeer

data class SubscriberInfo(
    val id: String,
    val accountCode: String,
    val displayName: String,
    val sipUsername: String,
)

data class VirtualNumberItem(
    val id: String,
    val numberE164: String,
    val numberType: String,
    val label: String,
    val isDefaultCli: Boolean,
)

data class RoutePreview(
    val routeDecision: String,
    val costPerMinInr: Double,
    val fallbackNumber: String = "",
    val ipOnline: Boolean? = null,
)

data class SipIceServer(
    val urls: String,
    val username: String? = null,
    val credential: String? = null,
)

data class SipCredentials(
    val sipUsername: String,
    val sipPassword: String,
    val sipDomain: String,
    val sipUri: String,
    val wssUrl: String,
    val iceServers: List<SipIceServer>,
    val signalWssUrl: String = "",
)

enum class CallPhase {
    IDLE,
    OUTGOING,
    INCOMING,
    ESTABLISHED,
}

data class CallStatsSnapshot(
    val iceState: String = "none",
    val codec: String = "-",
    val rttMs: Double? = null,
    val packetsSent: Long = 0,
    val packetsReceived: Long = 0,
    val bytesSent: Long = 0,
    val bytesReceived: Long = 0,
    val packetLossPct: Double = 0.0,
)

data class ConsentRecordItem(
    val id: String,
    val policyVersion: String,
    val consentType: String,
    val granted: Boolean,
    val recordedAt: String,
)

data class DpdpExportSummary(
    val accountCode: String,
    val numbersCount: Int,
    val devicesCount: Int,
    val consentsCount: Int,
    val cdrsCount: Int,
    val origIpCount: Int,
    val exportedAt: String,
)

data class PhoneUiState(
    val serverHost: String = "",
    val isLoggedIn: Boolean = false,
    val subscriber: SubscriberInfo? = null,
    val numbers: List<VirtualNumberItem> = emptyList(),
    val activeCli: String = "",
    val regStatus: String = "DISCONNECTED",
    val signalStatus: String = "DISCONNECTED",
    val iceRestartCount: Int = 0,
    val callPhase: CallPhase = CallPhase.IDLE,
    val remoteParty: String = "",
    val isMuted: Boolean = false,
    val isSpeaker: Boolean = false,
    val lastEvent: String = "Idle",
    val stats: CallStatsSnapshot = CallStatsSnapshot(),
    val durationSec: Int = 0,
    val fcmStatus: String = "Offline / LAN Mode",
    val lanActive: Boolean = false,
    val lanPeerId: String = "",
    val lanPort: Int = 0,
    val lanPeers: List<LanPeer> = emptyList(),
    val pairedPeerIds: Set<String> = emptySet(),
    val activePathTier: String = "direct_ip",
    val fsmState: String = "HEALTHY",
    val lastTransition: String = "",
)
