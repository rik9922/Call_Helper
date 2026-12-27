package com.callhelper.wifiphone.telecom

import android.app.Notification
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Person
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.media.Ringtone
import android.media.RingtoneManager
import android.net.wifi.WifiManager
import android.os.Binder
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import android.util.Log
import androidx.core.app.ServiceCompat
import com.callhelper.wifiphone.BuildConfig
import com.callhelper.wifiphone.CallHelperApp
import com.callhelper.wifiphone.net.CallPhase
import com.callhelper.wifiphone.lan.LanCallController
import com.callhelper.wifiphone.lan.LanCrypto
import com.callhelper.wifiphone.lan.LanDiscoveryManager
import com.callhelper.wifiphone.lan.LanPeer
import com.callhelper.wifiphone.lan.LanSignalingServer
import com.callhelper.wifiphone.lan.PairedPeerStore
import com.callhelper.wifiphone.net.AdaptivePathFsm
import com.callhelper.wifiphone.net.ControlApiClient
import com.callhelper.wifiphone.net.PathTransitionEvent
import com.callhelper.wifiphone.net.JsonSignalClient
import com.callhelper.wifiphone.net.KeystoreEd25519
import com.callhelper.wifiphone.net.NetworkMonitorHelper
import com.callhelper.wifiphone.net.PhoneUiState
import com.callhelper.wifiphone.net.SecureSessionStore
import com.callhelper.wifiphone.net.SipCredentials
import com.callhelper.wifiphone.net.SubscriberInfo
import com.callhelper.wifiphone.sip.SipWssClient
import org.json.JSONObject
import com.callhelper.wifiphone.ui.IncomingCallActivity
import com.callhelper.wifiphone.ui.MainActivity
import com.callhelper.wifiphone.webrtc.WebRtcAudioEngine
import com.google.firebase.messaging.FirebaseMessaging
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

/**
 * Foreground Service keeping SIM-less Wi-Fi SIP/WSS signaling alive, holding
 * WIFI_MODE_FULL_LOW_LATENCY during active calls (eliminating 2.4 GHz DTIM
 * power-save packet loss!), registering incoming calls with Jetpack Core-Telecom,
 * and firing full-screen lock-screen notifications.
 */
class CallForegroundService : Service(), SipWssClient.Listener, NetworkMonitorHelper.Listener, JsonSignalClient.Listener {

    inner class LocalBinder : Binder() {
        val service: CallForegroundService get() = this@CallForegroundService
    }

    private val binder = LocalBinder()
    private val serviceScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    lateinit var apiClient: ControlApiClient
        private set
    private lateinit var webrtc: WebRtcAudioEngine
    private lateinit var telecom: CallTelecomManager
    private lateinit var wakeLock: PowerManager.WakeLock
    private var wifiLock: WifiManager.WifiLock? = null
    private var ringtone: Ringtone? = null

    private var sipClient: SipWssClient? = null
    private var jsonSignalClient: JsonSignalClient? = null
    private var networkMonitor: NetworkMonitorHelper? = null
    private var lanDiscovery: LanDiscoveryManager? = null
    private var lanServer: LanSignalingServer? = null
    private var lanController: LanCallController? = null
    private var lanPeersJob: Job? = null
    private var currentCreds: SipCredentials? = null
    private var incomingCallId: String? = null
    private var incomingOfferSdp: String? = null
    private var pendingWakeCallId: String? = null
    @Volatile
    private var isAnswering: Boolean = false
    @Volatile
    private var isRestartingIce: Boolean = false
    @Volatile
    private var iceRestartStartMs: Long = 0L
    private var statsJob: Job? = null
    private var callStartMs: Long = 0L
    private val pathFsm = AdaptivePathFsm("direct_ip")
    private var activeCallSessionId: String = "session-init"
    private var lastRxPackets: Long = 0L
    private var lastRxProgressMs: Long = 0L
    private val pendingTransitions = ArrayDeque<Pair<String, PathTransitionEvent>>()
    private val pendingTransitionsLock = Any()
    private val transitionFlushMutex = Mutex()

    private val _uiState = MutableStateFlow(PhoneUiState())
    val uiState: StateFlow<PhoneUiState> = _uiState.asStateFlow()

    override fun onCreate() {
        super.onCreate()
        val savedHost = getSharedPreferences("callhelper_prefs", Context.MODE_PRIVATE)
            .getString("server_host", "")
            .orEmpty()
        apiClient = ControlApiClient(savedHost)
        _uiState.update {
            it.copy(
                serverHost = savedHost,
                fcmStatus = if (BuildConfig.FCM_CONFIGURED) "FCM Spark Configured" else "Offline / LAN Mode (no google-services.json)",
            )
        }
        webrtc = WebRtcAudioEngine(this)
        lanController = LanCallController(this, webrtc)
        telecom = CallTelecomManager(this)
        val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
        wakeLock = pm.newWakeLock(
            PowerManager.PARTIAL_WAKE_LOCK,
            "callhelper:ring_wakelock"
        )
        val wm = applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager
        val lockMode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            WifiManager.WIFI_MODE_FULL_LOW_LATENCY
        } else {
            @Suppress("DEPRECATION")
            WifiManager.WIFI_MODE_FULL_HIGH_PERF
        }
        wifiLock = wm.createWifiLock(lockMode, "callhelper:low_latency_voip").apply {
            setReferenceCounted(false)
        }
        networkMonitor = NetworkMonitorHelper(this, this).also { it.start() }
        startFgNotification("SIM-less Wi-Fi calling idle")
        Log.i(TAG, "CallForegroundService created")
    }

    override fun onBind(intent: Intent?): IBinder = binder

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_ANSWER -> answerIncoming()
            ACTION_DECLINE -> declineIncoming()
            ACTION_HANGUP -> hangupCall()
            ACTION_FCM_WAKEUP -> {
                val wakeCallId = intent.getStringExtra(EXTRA_WAKEUP_CALL_ID).orEmpty()
                val wakeCaller = intent.getStringExtra(EXTRA_WAKEUP_CALLER).orEmpty().ifBlank { "Unknown" }
                val wakeExpiresAtMs = intent.getLongExtra(EXTRA_WAKEUP_EXPIRES_AT_MS, System.currentTimeMillis() + 25_000L)
                handleFcmWakeup(wakeCallId, wakeCaller, wakeExpiresAtMs)
            }
            ACTION_AUTO_LOGIN -> {
                if (!BuildConfig.DEBUG) {
                    Log.w(TAG, "Ignoring ACTION_AUTO_LOGIN in non-debug build")
                    return START_STICKY
                }
                val host = intent.getStringExtra("server_host")?.trim().orEmpty()
                val acct = intent.getStringExtra("account")?.trim().orEmpty()
                val pass = intent.getStringExtra("password").orEmpty()
                if (host.isBlank() || acct.isBlank() || pass.isBlank()) {
                    Log.w(TAG, "ACTION_AUTO_LOGIN missing required extras")
                    return START_STICKY
                }
                serviceScope.launch {
                    try {
                        loginAndConnect(host, acct, pass)
                    } catch (e: Exception) {
                        Log.e(TAG, "Auto-login failed: ${e.message}")
                        _uiState.update { it.copy(lastEvent = "Login error: ${e.message}") }
                    }
                }
            }
            ACTION_DEBUG_CALL -> {
                if (BuildConfig.DEBUG) {
                    val target = intent.getStringExtra("target")?.trim().orEmpty()
                    if (target.isNotBlank()) placeCall(target)
                }
            }
            ACTION_DEBUG_HANGUP -> {
                if (BuildConfig.DEBUG) {
                    hangupCall()
                }
            }
            ACTION_LAN_START -> {
                if (BuildConfig.DEBUG) startOfflineLan()
            }
            ACTION_LAN_STOP -> {
                if (BuildConfig.DEBUG) stopOfflineLan()
            }
            ACTION_LAN_PAIR -> {
                if (BuildConfig.DEBUG) {
                    val pid = intent.getStringExtra("peer_id")?.trim().orEmpty()
                    val pub = intent.getStringExtra("pubkey_b64")?.trim().orEmpty()
                    val nm = intent.getStringExtra("name")?.trim().orEmpty().ifBlank { pid }
                    if (pid.isNotBlank() && pub.isNotBlank()) pairLanPeer(pid, pub, nm)
                }
            }
            ACTION_LAN_CALL -> {
                if (BuildConfig.DEBUG) {
                    val pid = intent.getStringExtra("peer_id")?.trim().orEmpty()
                    val peer = _uiState.value.lanPeers.firstOrNull { it.peerId == pid }
                        ?: _uiState.value.lanPeers.firstOrNull()
                    if (peer != null) {
                        placeOfflineLanCall(peer)
                    } else {
                        Log.w(TAG, "ACTION_LAN_CALL: no discovered peer matching '$pid'")
                    }
                }
            }
        }
        return START_STICKY
    }

    private fun startFgNotification(statusText: String) {
        val openIntent = Intent(this, MainActivity::class.java)
        val pi = PendingIntent.getActivity(this, 0, openIntent, PendingIntent.FLAG_IMMUTABLE)
        val notif = Notification.Builder(this, CallHelperApp.CHANNEL_SERVICE)
            .setContentTitle("Call_Helper Wi-Fi Phone")
            .setContentText(statusText)
            .setSmallIcon(android.R.drawable.sym_call_outgoing)
            .setOngoing(true)
            .setContentIntent(pi)
            .build()
        val fgsType = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            ServiceInfo.FOREGROUND_SERVICE_TYPE_PHONE_CALL
        } else {
            0
        }
        ServiceCompat.startForeground(this, NOTIF_FG_ID, notif, fgsType)
    }

    fun updateServerHost(host: String) {
        apiClient.setHost(host)
        _uiState.update { it.copy(serverHost = host) }
    }

    private suspend fun finishConnectAfterAuth(host: String, sub: SubscriberInfo, authMethod: String = "password") {
        getSharedPreferences("callhelper_prefs", Context.MODE_PRIVATE)
            .edit()
            .putString("server_host", host.trim())
            .apply()
        apiClient.jwtToken?.let { jwt ->
            SecureSessionStore.saveSession(this, host, sub.accountCode, authMethod, jwt, apiClient.refreshToken)
        }
        apiClient.onTokensRotated = { newJwt, newRt ->
            SecureSessionStore.saveSession(this, host, sub.accountCode, authMethod, newJwt, newRt)
        }
        val (activeCli, nums) = apiClient.getNumbers()
        val creds = apiClient.getSipCredentials()
        currentCreds = creds
        _uiState.update {
            it.copy(
                serverHost = host.trim(),
                isLoggedIn = true,
                subscriber = sub,
                numbers = nums,
                activeCli = activeCli.ifBlank { sub.accountCode },
                lastEvent = "Connecting WSS ${creds.wssUrl}",
            )
        }
        sipClient?.disconnect()
        sipClient = SipWssClient(creds, this).also { it.connect() }
        jsonSignalClient?.disconnect()
        if (creds.signalWssUrl.isNotBlank()) {
            jsonSignalClient = JsonSignalClient(
                signalWssUrl = creds.signalWssUrl,
                jwtProvider = { apiClient.jwtToken },
                listener = this,
            ).also { it.connect() }
        }
        syncPushTokenAsync()
    }

    private fun syncPushTokenAsync() {
        val deviceId = SecureSessionStore.getOrCreateDeviceId(this)
        val cached = SecureSessionStore.getFcmToken(this)
        if (!BuildConfig.FCM_CONFIGURED) {
            if (!cached.isNullOrBlank()) {
                serviceScope.launch {
                    runCatching { apiClient.registerPushToken(deviceId, cached, BuildConfig.VERSION_NAME) }
                }
            }
            _uiState.update { it.copy(fcmStatus = "Offline / LAN Mode (no google-services.json)") }
            return
        }
        runCatching {
            FirebaseMessaging.getInstance().token.addOnCompleteListener { task ->
                if (!task.isSuccessful) {
                    _uiState.update { it.copy(fcmStatus = "FCM token fetch failed") }
                    return@addOnCompleteListener
                }
                val token = task.result?.takeIf { it.isNotBlank() } ?: return@addOnCompleteListener
                SecureSessionStore.saveFcmToken(this, token)
                serviceScope.launch {
                    runCatching {
                        apiClient.registerPushToken(deviceId, token, BuildConfig.VERSION_NAME)
                        _uiState.update { it.copy(fcmStatus = "FCM Spark Active · Token Registered") }
                    }.onFailure { err ->
                        Log.w(TAG, "Push token upload failed: ${err.message}")
                        _uiState.update { it.copy(fcmStatus = "FCM upload error") }
                    }
                }
            }
        }.onFailure { err ->
            Log.w(TAG, "FirebaseMessaging unavailable: ${err.message}")
            _uiState.update { it.copy(fcmStatus = "Offline / LAN Mode") }
        }
    }

    private fun handleFcmWakeup(wakeCallId: String, wakeCaller: String, expiresAtMs: Long) {
        if (System.currentTimeMillis() > expiresAtMs) {
            Log.i(TAG, "Ignoring expired FCM wakeup callId=$wakeCallId")
            return
        }
        if (pendingWakeCallId == wakeCallId && _uiState.value.callPhase != CallPhase.IDLE) {
            Log.d(TAG, "Duplicate FCM wakeup ignored callId=$wakeCallId")
            return
        }
        pendingWakeCallId = wakeCallId
        if (!wakeLock.isHeld) wakeLock.acquire(25_000L)
        wifiLock?.acquire()
        if (_uiState.value.callPhase == CallPhase.IDLE) {
            _uiState.update {
                it.copy(
                    callPhase = CallPhase.INCOMING,
                    remoteParty = wakeCaller,
                    lastEvent = "FCM Wake-Up from $wakeCaller",
                )
            }
            showFullScreenIncomingNotification(wakeCaller)
            playRingtone()
            telecom.registerIncomingCall(
                callerDisplay = wakeCaller,
                callerAddress = wakeCaller,
                onAnswer = { answerIncoming() },
                onDisconnect = { declineIncoming() },
            )
        }
        // Restore saved session and reconnect SIP/WSS so Asterisk's INVITE bridges cleanly
        serviceScope.launch {
            runCatching {
                val session = SecureSessionStore.loadSession(this@CallForegroundService)
                    ?: throw IllegalStateException("No saved session for FCM wakeup")
                apiClient.setHost(session.serverHost)
                apiClient.jwtToken = session.jwtToken
                apiClient.refreshToken = session.refreshToken
                apiClient.onTokensRotated = { newJwt, newRt ->
                    SecureSessionStore.saveSession(this@CallForegroundService, session.serverHost, session.accountCode, session.authMethod, newJwt, newRt)
                }
                val creds = runCatching { apiClient.getSipCredentials() }.getOrElse {
                    if (session.authMethod == "ed25519") {
                        val nonce = apiClient.ed25519Challenge(session.accountCode)
                        val sig = KeystoreEd25519.signNonceBase64(this@CallForegroundService, nonce)
                        val sub = apiClient.ed25519Verify(session.accountCode, nonce, sig)
                        apiClient.jwtToken?.let { jwt ->
                            SecureSessionStore.saveSession(this@CallForegroundService, session.serverHost, sub.accountCode, "ed25519", jwt, apiClient.refreshToken)
                        }
                        apiClient.getSipCredentials()
                    } else {
                        throw it
                    }
                }
                currentCreds = creds
                sipClient?.disconnect()
                sipClient = SipWssClient(creds, this@CallForegroundService).also { it.connect() }
                Log.i(TAG, "FCM wakeup reconnecting SIP/WSS for acct=${session.accountCode}")
            }.onFailure { err ->
                Log.e(TAG, "FCM wakeup reconnect failed: ${err.message}")
            }
        }
    }

    suspend fun loginAndConnect(host: String, identifier: String, password: String) {
        apiClient.setHost(host)
        val sub = apiClient.login(identifier, password)
        finishConnectAfterAuth(host, sub, "password")
    }

    suspend fun loginWithEd25519(host: String, identifier: String) {
        apiClient.setHost(host)
        val nonce = apiClient.ed25519Challenge(identifier)
        val sig = KeystoreEd25519.signNonceBase64(this, nonce)
        val sub = apiClient.ed25519Verify(identifier, nonce, sig)
        finishConnectAfterAuth(host, sub, "ed25519")
    }

    suspend fun registerWithEd25519(
        host: String,
        accountCode: String,
        displayName: String,
        inviteCode: String? = null,
    ) {
        apiClient.setHost(host)
        val pubB64 = KeystoreEd25519.publicKeyBase64(this)
        val sub = apiClient.registerEd25519(accountCode, displayName, pubB64, inviteCode)
        finishConnectAfterAuth(host, sub, "ed25519")
    }

    suspend fun switchCli(numberId: String) {
        apiClient.setActiveCli(numberId)
        val (activeCli, nums) = apiClient.getNumbers()
        _uiState.update { it.copy(activeCli = activeCli, numbers = nums, lastEvent = "Switched CLI -> $activeCli") }
    }

    fun placeCall(target: String) {
        val cleaned = target.trim().replace(Regex("[\\s\\-().]"), "").removePrefix("+91").removePrefix("+")
        if (cleaned in setOf("112", "911", "100", "101", "102", "108", "999")) {
            _uiState.update { it.copy(lastEvent = "Emergency $cleaned requires cellular/native dialer") }
            return
        }
        val creds = currentCreds ?: return
        val client = sipClient ?: return
        val cli = _uiState.value.activeCli
        activeCallSessionId = "cs_${java.util.UUID.randomUUID().toString().replace("-", "").take(12)}"
        pathFsm.reset("direct_ip")
        lastRxPackets = 0L
        lastRxProgressMs = System.currentTimeMillis()
        flushPendingTransitions()
        _uiState.update { it.copy(callPhase = CallPhase.OUTGOING, remoteParty = target, activePathTier = "direct_ip", fsmState = "HEALTHY", lastEvent = "Dialing $target…") }
        telecom.registerOutgoingCall(
            calleeDisplay = target,
            calleeAddress = target,
            onDisconnect = { hangupCall() },
        )
        wifiLock?.acquire()
        serviceScope.launch {
            try {
                val offerSdp = webrtc.createOfferSdp(creds.iceServers) { ice ->
                    _uiState.update { s -> s.copy(stats = s.stats.copy(iceState = ice)) }
                }
                client.placeInvite(target, offerSdp, cli)
            } catch (e: Exception) {
                Log.e(TAG, "placeCall failed: ${e.message}")
                resetCallState("Call error: ${e.message}")
            }
        }
    }

    fun answerIncoming() {
        val callId = incomingCallId ?: return
        val offerSdp = incomingOfferSdp ?: return
        val creds = currentCreds ?: return
        val client = sipClient ?: return
        if (isAnswering || _uiState.value.callPhase == CallPhase.ESTABLISHED) {
            Log.d(TAG, "Ignoring duplicate answerIncoming() for callId=$callId")
            return
        }
        isAnswering = true
        activeCallSessionId = "cs_${java.util.UUID.randomUUID().toString().replace("-", "").take(12)}"
        pathFsm.reset("direct_ip")
        lastRxPackets = 0L
        lastRxProgressMs = System.currentTimeMillis()
        flushPendingTransitions()
        stopRingtone()
        cancelIncomingNotification()
        wifiLock?.acquire()
        serviceScope.launch {
            try {
                val answerSdp = webrtc.createAnswerSdp(offerSdp, creds.iceServers) { ice ->
                    _uiState.update { s -> s.copy(stats = s.stats.copy(iceState = ice)) }
                }
                client.answerIncoming(callId, answerSdp)
                telecom.markActive()
                callStartMs = System.currentTimeMillis()
                _uiState.update { it.copy(callPhase = CallPhase.ESTABLISHED, lastEvent = "Connected (Opus)") }
                startStatsLoop()
            } catch (e: Exception) {
                Log.e(TAG, "answerIncoming failed: ${e.message}")
                resetCallState("Answer error: ${e.message}")
            }
        }
    }

    fun declineIncoming() {
        val callId = incomingCallId ?: return
        stopRingtone()
        cancelIncomingNotification()
        sipClient?.rejectIncoming(callId)
        telecom.markDisconnected(local = true)
        resetCallState("Declined")
    }

    fun hangupCall() {
        stopRingtone()
        cancelIncomingNotification()
        sipClient?.hangup()
        telecom.markDisconnected(local = true)
        resetCallState("Call ended")
    }

    fun startOfflineLan(displayName: String = "android-poco-lan") {
        if (lanServer != null) return
        serviceScope.launch {
            runCatching {
                val peerId = KeystoreEd25519.peerIdHex16(this@CallForegroundService)
                val server = LanSignalingServer(
                    context = this@CallForegroundService,
                    displayName = displayName,
                    scope = serviceScope,
                    preferredPort = 8768,
                    requirePaired = false,
                    onVerifiedOffer = { offer ->
                        val fromName = offer.optString("name", offer.optString("peer_id"))
                        _uiState.update {
                            it.copy(callPhase = CallPhase.ESTABLISHED, remoteParty = "$fromName (LAN)", lastEvent = "Verified LAN call from $fromName")
                        }
                        wifiLock?.acquire()
                        callStartMs = System.currentTimeMillis()
                        val ans = requireNotNull(lanController).handleIncomingLanOffer(offer, displayName) { ice ->
                            _uiState.update { s -> s.copy(stats = s.stats.copy(iceState = ice)) }
                        }
                        startStatsLoop()
                        ans
                    },
                )
                val port = server.start()
                lanServer = server
                val disc = LanDiscoveryManager(this@CallForegroundService, displayName, port)
                disc.start()
                lanDiscovery = disc
                lanPeersJob?.cancel()
                lanPeersJob = serviceScope.launch {
                    disc.peers.collect { list ->
                        _uiState.update { it.copy(lanPeers = list) }
                    }
                }
                _uiState.update {
                    it.copy(
                        lanActive = true,
                        lanPeerId = peerId,
                        lanPort = port,
                        pairedPeerIds = PairedPeerStore.getPeerIds(this@CallForegroundService),
                        lastEvent = "Offline LAN active ($peerId:$port)",
                    )
                }
                Log.i(TAG, "OFFLINE_LAN_STARTED peerId=$peerId port=$port")
            }.onFailure { err ->
                Log.e(TAG, "startOfflineLan failed: ${err.message}", err)
                _uiState.update { it.copy(lastEvent = "LAN error: ${err.message}") }
            }
        }
    }

    fun stopOfflineLan() {
        lanPeersJob?.cancel()
        lanPeersJob = null
        lanDiscovery?.stop()
        lanDiscovery = null
        lanServer?.stop()
        lanServer = null
        _uiState.update {
            it.copy(lanActive = false, lanPort = 0, lanPeers = emptyList(), lastEvent = "Offline LAN stopped")
        }
    }

    fun pairLanPeer(peerId: String, pubkeyB64: String, name: String) {
        runCatching {
            PairedPeerStore.pair(this, peerId, pubkeyB64, name)
            _uiState.update {
                it.copy(
                    pairedPeerIds = PairedPeerStore.getPeerIds(this),
                    lastEvent = "Paired Ed25519 peer $name ($peerId)",
                )
            }
            Log.i(TAG, "LAN_PEER_PAIRED peerId=$peerId name=$name")
        }.onFailure { err ->
            Log.w(TAG, "pairLanPeer failed: ${err.message}")
            _uiState.update { it.copy(lastEvent = "Pair error: ${err.message}") }
        }
    }

    fun placeOfflineLanCall(peer: LanPeer, localName: String = "android-poco-lan") {
        val ctrl = lanController ?: return
        activeCallSessionId = "lan_${java.util.UUID.randomUUID().toString().replace("-", "").take(12)}"
        pathFsm.reset("lan_p2p")
        lastRxPackets = 0L
        lastRxProgressMs = System.currentTimeMillis()
        _uiState.update {
            it.copy(callPhase = CallPhase.OUTGOING, remoteParty = "${peer.name} (LAN)", activePathTier = "lan_p2p", fsmState = "HEALTHY", lastEvent = "Direct LAN call -> ${peer.name}")
        }
        wifiLock?.acquire()
        serviceScope.launch {
            runCatching {
                ctrl.placeDirectLanCall(peer, localName) { ice ->
                    _uiState.update { s -> s.copy(stats = s.stats.copy(iceState = ice)) }
                }
                callStartMs = System.currentTimeMillis()
                _uiState.update { it.copy(callPhase = CallPhase.ESTABLISHED, lastEvent = "Verified LAN Opus connected (${peer.name})") }
                startStatsLoop()
            }.onFailure { err ->
                Log.e(TAG, "placeOfflineLanCall failed: ${err.message}", err)
                resetCallState("LAN call error: ${err.message}")
            }
        }
    }

    fun toggleMute() {
        val next = !_uiState.value.isMuted
        webrtc.setMuted(next)
        _uiState.update { it.copy(isMuted = next) }
    }

    fun toggleSpeaker() {
        val next = !_uiState.value.isSpeaker
        webrtc.setSpeakerphone(next)
        _uiState.update { it.copy(isSpeaker = next) }
    }

    fun logout() {
        val deviceId = SecureSessionStore.getOrCreateDeviceId(this)
        val tokenCopy = apiClient.jwtToken
        val hostCopy = _uiState.value.serverHost
        if (!tokenCopy.isNullOrBlank() && hostCopy.isNotBlank()) {
            serviceScope.launch {
                runCatching {
                    ControlApiClient(hostCopy).apply { jwtToken = tokenCopy }.deletePushToken(deviceId)
                }
            }
        }
        SecureSessionStore.clearSession(this)
        hangupCall()
        sipClient?.disconnect()
        sipClient = null
        jsonSignalClient?.disconnect()
        jsonSignalClient = null
        currentCreds = null
        apiClient.jwtToken = null
        _uiState.update {
            PhoneUiState(
                serverHost = it.serverHost,
                fcmStatus = if (BuildConfig.FCM_CONFIGURED) "FCM Spark Configured" else "Offline / LAN Mode (no google-services.json)",
            )
        }
        startFgNotification("Signed out")
    }

    private fun enqueuePathTransition(ev: PathTransitionEvent, flushNow: Boolean = true) {
        val sid = activeCallSessionId
        Log.i(TAG, "PATH_TRANSITION session=$sid from=${ev.fromPath} to=${ev.toPath} state=${ev.fsmState} trigger=${ev.triggerMetric} ms=${ev.transitionMs}")
        _uiState.update {
            it.copy(
                activePathTier = ev.toPath,
                fsmState = ev.fsmState,
                lastTransition = "${ev.fromPath}→${ev.toPath} (${ev.fsmState}: ${ev.triggerMetric})",
            )
        }
        synchronized(pendingTransitionsLock) {
            if (pendingTransitions.size >= MAX_PENDING_TRANSITIONS) {
                pendingTransitions.removeFirst()
            }
            pendingTransitions.addLast(sid to ev)
        }
        if (flushNow) {
            flushPendingTransitions()
        }
    }

    private fun flushPendingTransitions() {
        serviceScope.launch {
            transitionFlushMutex.withLock {
                while (true) {
                    val head = synchronized(pendingTransitionsLock) {
                        pendingTransitions.firstOrNull()
                    } ?: break
                    val (sid, item) = head
                    val ok = apiClient.recordPathTransition(
                        callSessionId = sid,
                        fromPath = item.fromPath,
                        toPath = item.toPath,
                        fsmState = item.fsmState,
                        triggerMetric = item.triggerMetric,
                        transitionMs = item.transitionMs,
                        ewmaRttMs = item.ewmaRttMs,
                        ewmaLossPct = item.ewmaLossPct,
                    )
                    if (!ok) {
                        // Preserve strict FIFO ordering until connectivity returns.
                        break
                    }
                    synchronized(pendingTransitionsLock) {
                        if (pendingTransitions.firstOrNull() == head) {
                            pendingTransitions.removeFirst()
                        }
                    }
                }
            }
        }
    }

    // ---- NetworkMonitorHelper.Listener ----

    override fun onNetworkLost() {
        Log.i(TAG, "NET_LOST observed by CallForegroundService")
        if (_uiState.value.callPhase == CallPhase.ESTABLISHED) {
            val ev = pathFsm.onHardDrop("network_lost")
            enqueuePathTransition(ev, flushNow = false)
            _uiState.update { it.copy(lastEvent = "Network lost — awaiting reconnect") }
        } else {
            _uiState.update { it.copy(lastEvent = "Network lost — awaiting reconnect") }
        }
    }

    override fun onNetworkRestored(transportLabel: String, switched: Boolean) {
        Log.i(TAG, "NET_RESTORED transport=$transportLabel switched=$switched")
        sipClient?.forceReconnectNow()
        jsonSignalClient?.forceReconnectNow()
        if (_uiState.value.callPhase == CallPhase.ESTABLISHED && webrtc.isActive() && !isRestartingIce) {
            isRestartingIce = true
            iceRestartStartMs = System.currentTimeMillis()
            serviceScope.launch {
                try {
                    // Brief wait for WSS transport to re-register before sending re-INVITE
                    val deadline = System.currentTimeMillis() + 3000L
                    while (_uiState.value.regStatus != "REGISTERED" && System.currentTimeMillis() < deadline) {
                        delay(150L)
                    }
                    flushPendingTransitions()
                    delay(200L)
                    Log.i(TAG, "ICE_RESTART_TRIGGERED transport=$transportLabel")
                    val newOffer = webrtc.restartIceOffer()
                    sipClient?.sendReInvite(newOffer)
                    _uiState.update {
                        it.copy(
                            iceRestartCount = it.iceRestartCount + 1,
                            lastEvent = "ICE restart sent ($transportLabel)",
                        )
                    }
                } catch (e: Exception) {
                    Log.e(TAG, "ICE restart failed: ${e.message}")
                    isRestartingIce = false
                }
            }
        }
    }

    // ---- JsonSignalClient.Listener ----

    override fun onSignalStatusChanged(status: String, detail: String) {
        Log.i(TAG, "SIGNAL_STATUS -> $status ($detail)")
        _uiState.update { it.copy(signalStatus = status) }
    }

    override fun onSignalMessage(msg: JSONObject) {
        Log.d(TAG, "SIGNAL_MSG type=${msg.optString("type")}")
    }

    // ---- SipWssClient.Listener ----

    override fun onIncomingReInvite(callId: String, sdpOffer: String) {
        if (!webrtc.isActive()) return
        serviceScope.launch {
            runCatching {
                val answerSdp = webrtc.handleRemoteReOffer(sdpOffer)
                sipClient?.answerReInvite(callId, answerSdp)
                Log.i(TAG, "Answered incoming re-INVITE callId=$callId")
            }.onFailure { err ->
                Log.w(TAG, "Failed answering re-INVITE: ${err.message}")
            }
        }
    }

    override fun onReInviteAnswered(callId: String, sdpAnswer: String) {
        serviceScope.launch {
            runCatching {
                webrtc.applyRemoteAnswerSdp(sdpAnswer)
                val elapsed = if (iceRestartStartMs > 0L) System.currentTimeMillis() - iceRestartStartMs else -1L
                Log.i(TAG, "ICE_RESTART_COMPLETE callId=$callId elapsedMs=$elapsed")
                val ev = pathFsm.onRecovered("ice_restart_complete", elapsed.coerceAtLeast(0L).toInt())
                enqueuePathTransition(ev, flushNow = true)
                _uiState.update { it.copy(lastEvent = "ICE recovered (${elapsed}ms)") }
            }.onFailure { err ->
                Log.w(TAG, "Failed applying re-INVITE answer: ${err.message}")
            }.also {
                isRestartingIce = false
            }
        }
    }

    override fun onRegistrationChanged(status: String, detail: String) {
        Log.i(TAG, "SIP REG -> $status ($detail)")
        _uiState.update { it.copy(regStatus = status, lastEvent = detail) }
        startFgNotification("${_uiState.value.subscriber?.accountCode ?: ""} · $status")
    }

    override fun onIncomingInvite(callId: String, fromParty: String, sdpOffer: String) {
        if (incomingCallId == callId) {
            Log.d(TAG, "Ignoring re-INVITE / duplicate INVITE for callId=$callId")
            return
        }
        Log.i(TAG, "INCOMING INVITE callId=$callId from=$fromParty")
        val alreadyWakingUi = pendingWakeCallId != null
        pendingWakeCallId = null
        incomingCallId = callId
        incomingOfferSdp = sdpOffer
        isAnswering = false
        _uiState.update {
            it.copy(
                callPhase = CallPhase.INCOMING,
                remoteParty = fromParty,
                lastEvent = "Incoming call from $fromParty",
            )
        }
        if (alreadyWakingUi) {
            // FCM wakeup already posted CallStyle notification, ringtone & Core-Telecom call.
            return
        }
        // Hold a timed PARTIAL_WAKE_LOCK while Notification.CallStyle + fullScreenIntent wakes the screen
        if (!wakeLock.isHeld) wakeLock.acquire(30_000L)
        wifiLock?.acquire()
        val fullIntent = Intent(this, IncomingCallActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP
            putExtra("caller", fromParty)
        }
        try {
            startActivity(fullIntent)
        } catch (e: Exception) {
            Log.w(TAG, "startActivity(IncomingCallActivity) warning: ${e.message}")
        }
        showFullScreenIncomingNotification(fromParty)
        playRingtone()
        telecom.registerIncomingCall(
            callerDisplay = fromParty,
            callerAddress = fromParty,
            onAnswer = { answerIncoming() },
            onDisconnect = { declineIncoming() },
        )
    }

    override fun onOutgoingAnswered(callId: String, sdpAnswer: String) {
        serviceScope.launch {
            try {
                webrtc.applyRemoteAnswerSdp(sdpAnswer)
                callStartMs = System.currentTimeMillis()
                _uiState.update { it.copy(callPhase = CallPhase.ESTABLISHED, lastEvent = "Connected (Opus)") }
                startStatsLoop()
            } catch (e: Exception) {
                Log.e(TAG, "applyRemoteAnswer failed: ${e.message}")
            }
        }
    }

    override fun onCallEnded(callId: String, reason: String) {
        Log.i(TAG, "Call ended callId=$callId reason=$reason")
        stopRingtone()
        cancelIncomingNotification()
        telecom.markDisconnected(local = false)
        resetCallState(reason)
    }

    private fun startStatsLoop() {
        statsJob?.cancel()
        statsJob = serviceScope.launch {
            while (_uiState.value.callPhase == CallPhase.ESTABLISHED) {
                val snap = webrtc.readStats()
                val nowMs = System.currentTimeMillis()
                val hasFreshRx = snap.packetsReceived > lastRxPackets
                if (hasFreshRx) {
                    lastRxPackets = snap.packetsReceived
                    lastRxProgressMs = nowMs
                }
                val silenceMs = if (lastRxProgressMs > 0L) nowMs - lastRxProgressMs else 0L
                val tr = pathFsm.onSample(snap.rttMs ?: 0.0, snap.packetLossPct, silenceMs, hasFreshRx)
                if (tr != null) enqueuePathTransition(tr, flushNow = true)
                val dur = ((nowMs - callStartMs) / 1000L).toInt().coerceAtLeast(0)
                _uiState.update { it.copy(stats = snap, durationSec = dur) }
                Log.d(TAG, "RTCStats ice=${snap.iceState} codec=${snap.codec} tx=${snap.packetsSent} rx=${snap.packetsReceived} rtt=${snap.rttMs}ms")
                delay(1000L)
            }
        }
    }

    private fun resetCallState(reason: String) {
        flushPendingTransitions()
        statsJob?.cancel()
        statsJob = null
        incomingCallId = null
        incomingOfferSdp = null
        pendingWakeCallId = null
        isAnswering = false
        webrtc.close()
        if (wakeLock.isHeld) wakeLock.release()
        if (wifiLock?.isHeld == true) wifiLock?.release()
        _uiState.update {
            it.copy(
                callPhase = CallPhase.IDLE,
                remoteParty = "",
                isMuted = false,
                isSpeaker = false,
                durationSec = 0,
                lastEvent = reason,
            )
        }
    }

    private fun playRingtone() {
        try {
            val uri = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_RINGTONE)
            ringtone = RingtoneManager.getRingtone(applicationContext, uri)?.apply {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) isLooping = true
                play()
            }
        } catch (e: Exception) {
            Log.w(TAG, "Ringtone warning: ${e.message}")
        }
    }

    private fun stopRingtone() {
        try { ringtone?.stop() } catch (_: Exception) {}
        ringtone = null
    }

    private fun showFullScreenIncomingNotification(caller: String) {
        val fullIntent = Intent(this, IncomingCallActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP
            putExtra("caller", caller)
        }
        val fullPi = PendingIntent.getActivity(this, 10, fullIntent, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        val ansPi = PendingIntent.getService(
            this, 11, Intent(this, CallForegroundService::class.java).apply { action = ACTION_ANSWER },
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        val decPi = PendingIntent.getService(
            this, 12, Intent(this, CallForegroundService::class.java).apply { action = ACTION_DECLINE },
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        val notif = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            val person = Person.Builder().setName(caller).setImportant(true).build()
            Notification.Builder(this, CallHelperApp.CHANNEL_INCOMING)
                .setSmallIcon(android.R.drawable.sym_call_incoming)
                .setStyle(Notification.CallStyle.forIncomingCall(person, decPi, ansPi))
                .setFullScreenIntent(fullPi, true)
                .setCategory(Notification.CATEGORY_CALL)
                .setVisibility(Notification.VISIBILITY_PUBLIC)
                .setOngoing(true)
                .build()
        } else {
            Notification.Builder(this, CallHelperApp.CHANNEL_INCOMING)
                .setSmallIcon(android.R.drawable.sym_call_incoming)
                .setContentTitle("Incoming Free Call")
                .setContentText(caller)
                .setFullScreenIntent(fullPi, true)
                .setCategory(Notification.CATEGORY_CALL)
                .setVisibility(Notification.VISIBILITY_PUBLIC)
                .setOngoing(true)
                .build()
        }
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.notify(NOTIF_INCOMING_ID, notif)
    }

    private fun cancelIncomingNotification() {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.cancel(NOTIF_INCOMING_ID)
    }

    override fun onDestroy() {
        stopRingtone()
        stopOfflineLan()
        networkMonitor?.stop()
        sipClient?.disconnect()
        jsonSignalClient?.disconnect()
        webrtc.close()
        super.onDestroy()
    }

    companion object {
        private const val TAG = "CallHelperService"
        private const val NOTIF_FG_ID = 1001
        private const val NOTIF_INCOMING_ID = 2001
        private const val MAX_PENDING_TRANSITIONS = 50
        const val ACTION_ANSWER = "com.callhelper.wifiphone.ACTION_ANSWER"
        const val ACTION_DECLINE = "com.callhelper.wifiphone.ACTION_DECLINE"
        const val ACTION_HANGUP = "com.callhelper.wifiphone.ACTION_HANGUP"
        const val ACTION_AUTO_LOGIN = "com.callhelper.wifiphone.ACTION_AUTO_LOGIN"
        const val ACTION_DEBUG_CALL = "com.callhelper.wifiphone.ACTION_DEBUG_CALL"
        const val ACTION_DEBUG_HANGUP = "com.callhelper.wifiphone.ACTION_DEBUG_HANGUP"
        const val ACTION_LAN_START = "com.callhelper.wifiphone.ACTION_LAN_START"
        const val ACTION_LAN_STOP = "com.callhelper.wifiphone.ACTION_LAN_STOP"
        const val ACTION_LAN_PAIR = "com.callhelper.wifiphone.ACTION_LAN_PAIR"
        const val ACTION_LAN_CALL = "com.callhelper.wifiphone.ACTION_LAN_CALL"
        const val ACTION_FCM_WAKEUP = "com.callhelper.wifiphone.ACTION_FCM_WAKEUP"
        const val EXTRA_WAKEUP_CALL_ID = "wakeup_call_id"
        const val EXTRA_WAKEUP_CALLER = "wakeup_caller"
        const val EXTRA_WAKEUP_EXPIRES_AT_MS = "wakeup_expires_at_ms"
    }
}
