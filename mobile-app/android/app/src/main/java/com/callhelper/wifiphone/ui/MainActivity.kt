package com.callhelper.wifiphone.ui

import android.Manifest
import android.app.NotificationManager
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.ServiceConnection
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.IBinder
import android.os.PowerManager
import android.provider.Settings
import android.util.Log
import androidx.core.content.ContextCompat
import androidx.lifecycle.lifecycleScope
import com.callhelper.wifiphone.BuildConfig
import com.callhelper.wifiphone.net.ControlApiClient
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.callhelper.wifiphone.lan.LanCrypto
import com.callhelper.wifiphone.net.CallPhase
import com.callhelper.wifiphone.net.KeystoreEd25519
import com.callhelper.wifiphone.net.PhoneUiState
import com.callhelper.wifiphone.net.RoutePreview
import com.callhelper.wifiphone.telecom.CallForegroundService
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

class MainActivity : ComponentActivity() {

    private var boundService by mutableStateOf<CallForegroundService?>(null)
    private var bound = false

    private val connection = object : ServiceConnection {
        override fun onServiceConnected(name: ComponentName?, service: IBinder?) {
            val binder = service as CallForegroundService.LocalBinder
            boundService = binder.service
            bound = true
        }

        override fun onServiceDisconnected(name: ComponentName?) {
            boundService = null
            bound = false
        }
    }

    private val permLauncher = registerForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) { }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (BuildConfig.DEBUG && intent?.getStringExtra("debug_action") == "stop_service") {
            stopService(Intent(this, CallForegroundService::class.java))
            finish()
            return
        }
        val perms = buildList {
            add(Manifest.permission.RECORD_AUDIO)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                add(Manifest.permission.POST_NOTIFICATIONS)
            }
        }
        permLauncher.launch(perms.toTypedArray())

        val svcIntent = Intent(this, CallForegroundService::class.java)
        startForegroundService(svcIntent)
        bindService(svcIntent, connection, Context.BIND_AUTO_CREATE)

        if (BuildConfig.DEBUG) {
            handleDebugIntent(intent)
        }

        setContent {
            MaterialTheme {
                Surface(modifier = Modifier.fillMaxSize(), color = Color(0xFFF8FAFC)) {
                    val svc = boundService
                    if (svc == null) {
                        Column(
                            modifier = Modifier.fillMaxSize(),
                            verticalArrangement = Arrangement.Center,
                            horizontalAlignment = Alignment.CenterHorizontally,
                        ) {
                            Text("Starting Call_Helper service…", color = Color(0xFF64748B))
                        }
                    } else {
                        CallHelperScreen(svc)
                    }
                }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        if (BuildConfig.DEBUG) {
            handleDebugIntent(intent)
        }
    }

    private fun handleDebugIntent(intent: Intent?) {
        when (intent?.getStringExtra("debug_action")) {
            "auto_login" -> {
                val h = intent.getStringExtra("server_host")?.trim().orEmpty()
                val a = intent.getStringExtra("account")?.trim().orEmpty()
                val p = intent.getStringExtra("password").orEmpty()
                if (h.isNotBlank() && a.isNotBlank() && p.isNotBlank()) {
                    startForegroundService(Intent(this, CallForegroundService::class.java).apply {
                        action = CallForegroundService.ACTION_AUTO_LOGIN
                        putExtra("server_host", h)
                        putExtra("account", a)
                        putExtra("password", p)
                    })
                }
            }
            "stop_service" -> {
                if (bound) {
                    unbindService(connection)
                    bound = false
                }
                stopService(Intent(this, CallForegroundService::class.java))
                finish()
            }
            "answer" -> startForegroundService(Intent(this, CallForegroundService::class.java).apply {
                action = CallForegroundService.ACTION_ANSWER
            })
            "call" -> {
                val target = intent.getStringExtra("target")?.trim().orEmpty()
                if (target.isNotBlank()) {
                    startForegroundService(Intent(this, CallForegroundService::class.java).apply {
                        action = CallForegroundService.ACTION_DEBUG_CALL
                        putExtra("target", target)
                    })
                }
            }
            "hangup" -> startForegroundService(Intent(this, CallForegroundService::class.java).apply {
                action = CallForegroundService.ACTION_DEBUG_HANGUP
            })
            "lan_start" -> startForegroundService(Intent(this, CallForegroundService::class.java).apply {
                action = CallForegroundService.ACTION_LAN_START
            })
            "lan_stop" -> startForegroundService(Intent(this, CallForegroundService::class.java).apply {
                action = CallForegroundService.ACTION_LAN_STOP
            })
            "lan_pair" -> startForegroundService(Intent(this, CallForegroundService::class.java).apply {
                action = CallForegroundService.ACTION_LAN_PAIR
                putExtra("peer_id", intent.getStringExtra("peer_id"))
                putExtra("pubkey_b64", intent.getStringExtra("pubkey_b64"))
                putExtra("name", intent.getStringExtra("name"))
            })
            "lan_call" -> startForegroundService(Intent(this, CallForegroundService::class.java).apply {
                action = CallForegroundService.ACTION_LAN_CALL
                putExtra("peer_id", intent.getStringExtra("peer_id"))
            })
        }
        val dbgHost = intent?.getStringExtra("debug_ed25519_host")?.trim().orEmpty()
        val dbgAcct = intent?.getStringExtra("debug_ed25519_acct")?.trim().orEmpty()
        val dbgInvite = intent?.getStringExtra("debug_ed25519_invite")?.trim()
        if (dbgHost.isNotBlank() && dbgAcct.isNotBlank()) {
            lifecycleScope.launch(Dispatchers.IO) {
                runCatching {
                    val api = ControlApiClient(dbgHost)
                    val pubB64 = KeystoreEd25519.publicKeyBase64(this@MainActivity)
                    val fp = KeystoreEd25519.sha256Fingerprint(this@MainActivity)
                    api.registerEd25519(dbgAcct, "Android Ed25519 Probe", pubB64, dbgInvite)
                    val nonce = api.ed25519Challenge(dbgAcct)
                    val sig = KeystoreEd25519.signNonceBase64(this@MainActivity, nonce)
                    val sub = api.ed25519Verify(dbgAcct, nonce, sig)
                    val creds = api.getSipCredentials()
                    Log.i("CallHelperEd25519", "ED25519_E2E_PASS acct=${sub.accountCode} sha256=$fp sip=${creds.sipUsername}")
                }.onFailure { err ->
                    Log.e("CallHelperEd25519", "ED25519_E2E_FAIL ${err.message}", err)
                }
            }
        }
    }

    override fun onDestroy() {
        if (bound) {
            unbindService(connection)
            bound = false
        }
        super.onDestroy()
    }
}

@Composable
private fun CallHelperScreen(service: CallForegroundService) {
    val state by service.uiState.collectAsState()
    val scope = rememberCoroutineScope()

    if (!state.isLoggedIn) {
        LoginView(
            service = service,
            state = state,
            defaultHost = state.serverHost,
            statusEvent = state.lastEvent,
            onPasswordLogin = { host, id, pw ->
                scope.launch(Dispatchers.IO) {
                    runCatching { service.loginAndConnect(host, id, pw) }
                }
            },
            onEd25519Login = { host, id ->
                scope.launch(Dispatchers.IO) {
                    runCatching { service.loginWithEd25519(host, id) }
                }
            },
            onEd25519Register = { host, acct, name, invite ->
                scope.launch(Dispatchers.IO) {
                    runCatching { service.registerWithEd25519(host, acct, name, invite) }
                }
            },
        )
    } else {
        DialerView(service, state)
    }
}

@Composable
private fun LoginView(
    service: CallForegroundService,
    state: PhoneUiState,
    defaultHost: String,
    statusEvent: String,
    onPasswordLogin: (String, String, String) -> Unit,
    onEd25519Login: (String, String) -> Unit,
    onEd25519Register: (String, String, String, String?) -> Unit,
) {
    val context = LocalContext.current
    var host by remember { mutableStateOf(defaultHost) }
    var account by remember { mutableStateOf("1002") }
    var displayName by remember { mutableStateOf("SIM-less Android") }
    var inviteCode by remember { mutableStateOf("") }
    var password by remember { mutableStateOf("") }
    var useEd25519 by remember { mutableStateOf(false) }
    var keyFp by remember { mutableStateOf("generating…") }

    LaunchedEffect(Unit) {
        keyFp = withContext(Dispatchers.IO) {
            runCatching { KeystoreEd25519.sha256Fingerprint(context) }.getOrDefault("unavailable")
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(24.dp),
        verticalArrangement = Arrangement.Center,
    ) {
        Text("Call_Helper", fontSize = 28.sp, fontWeight = FontWeight.Bold, color = Color(0xFF0F172A))
        Text("SIM-less Wi-Fi Phone · Zero SMS OTP · ₹0 Lab", fontSize = 13.sp, color = Color(0xFF64748B))
        Spacer(modifier = Modifier.height(20.dp))

        Card(
            colors = CardDefaults.cardColors(containerColor = Color.White),
            shape = RoundedCornerShape(16.dp),
            modifier = Modifier.fillMaxWidth(),
        ) {
            Column(modifier = Modifier.padding(20.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(
                        onClick = { useEd25519 = false },
                        modifier = Modifier.weight(1f),
                    ) { Text(if (!useEd25519) "• Password" else "Password") }
                    OutlinedButton(
                        onClick = { useEd25519 = true },
                        modifier = Modifier.weight(1f),
                    ) { Text(if (useEd25519) "• Ed25519 Key" else "Ed25519 Key") }
                }

                OutlinedTextField(
                    value = host,
                    onValueChange = { host = it },
                    label = { Text("Mac Wi-Fi / Tailscale IP") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                OutlinedTextField(
                    value = account,
                    onValueChange = { account = it },
                    label = { Text("Account ID or Email") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                if (!useEd25519) {
                    OutlinedTextField(
                        value = password,
                        onValueChange = { password = it },
                        label = { Text("Password") },
                        singleLine = true,
                        visualTransformation = PasswordVisualTransformation(),
                        modifier = Modifier.fillMaxWidth(),
                    )
                    Button(
                        onClick = { onPasswordLogin(host, account, password) },
                        enabled = host.isNotBlank() && account.isNotBlank() && password.isNotBlank(),
                        colors = ButtonDefaults.buttonColors(containerColor = Color(0xFF2563EB)),
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Text("Sign In & Register WSS")
                    }
                } else {
                    OutlinedTextField(
                        value = displayName,
                        onValueChange = { displayName = it },
                        label = { Text("Display Name (for signup)") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    OutlinedTextField(
                        value = inviteCode,
                        onValueChange = { inviteCode = it },
                        label = { Text("Invite Code (for signup)") },
                        singleLine = true,
                        visualTransformation = PasswordVisualTransformation(),
                        modifier = Modifier.fillMaxWidth(),
                    )
                    Button(
                        onClick = { onEd25519Login(host, account) },
                        enabled = host.isNotBlank() && account.isNotBlank(),
                        colors = ButtonDefaults.buttonColors(containerColor = Color(0xFF2563EB)),
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Text("Sign In with Ed25519")
                    }
                    OutlinedButton(
                        onClick = { onEd25519Register(host, account, displayName, inviteCode.takeIf { it.isNotBlank() }) },
                        enabled = host.isNotBlank() && account.isNotBlank(),
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Text("Register Account with Ed25519")
                    }
                }
                Text(
                    "Ed25519 SHA-256: $keyFp",
                    fontSize = 11.sp,
                    color = Color(0xFF64748B),
                    fontFamily = FontFamily.Monospace,
                )
                Text(statusEvent, fontSize = 11.sp, color = Color(0xFF475569))
            }
        }
        Spacer(modifier = Modifier.height(14.dp))
        OfflineLanCard(service = service, state = state)
    }
}

@Composable
private fun DialerView(service: CallForegroundService, state: PhoneUiState) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var target by remember { mutableStateOf("") }
    var route by remember { mutableStateOf<RoutePreview?>(null) }
    var cliMenuOpen by remember { mutableStateOf(false) }

    LaunchedEffect(target, state.subscriber?.accountCode) {
        val cleaned = target.trim()
        if (cleaned.isBlank()) {
            route = null
            return@LaunchedEffect
        }
        delay(250)
        val preview = withContext(Dispatchers.IO) {
            runCatching {
                service.apiClient.resolveRoute(cleaned, state.subscriber?.accountCode ?: "1002")
            }.getOrNull()
        }
        route = preview
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(20.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column {
                Text("Account ${state.subscriber?.accountCode}", fontWeight = FontWeight.Bold, fontSize = 18.sp, color = Color(0xFF0F172A))
                Text(state.serverHost, fontSize = 12.sp, color = Color(0xFF64748B), fontFamily = FontFamily.Monospace)
            }
            val badgeBg = if (state.regStatus == "REGISTERED") Color(0xFFECFDF5) else Color(0xFFFEF3C7)
            val badgeFg = if (state.regStatus == "REGISTERED") Color(0xFF065F46) else Color(0xFF92400E)
            Text(
                text = state.regStatus,
                color = badgeFg,
                fontSize = 12.sp,
                fontWeight = FontWeight.SemiBold,
                modifier = Modifier
                    .background(badgeBg, RoundedCornerShape(99.dp))
                    .padding(horizontal = 12.dp, vertical = 6.dp),
            )
        }

        // Multi-number CLI switcher
        Card(colors = CardDefaults.cardColors(containerColor = Color.White), shape = RoundedCornerShape(16.dp)) {
            Column(modifier = Modifier.padding(16.dp).fillMaxWidth()) {
                Text("OUTBOUND CALLER ID", fontSize = 11.sp, fontWeight = FontWeight.SemiBold, color = Color(0xFF64748B))
                Spacer(modifier = Modifier.height(6.dp))
                OutlinedButton(onClick = { cliMenuOpen = true }, modifier = Modifier.fillMaxWidth()) {
                    Text(state.activeCli.ifBlank { "Default" }, fontFamily = FontFamily.Monospace)
                }
                DropdownMenu(expanded = cliMenuOpen, onDismissRequest = { cliMenuOpen = false }) {
                    state.numbers.forEach { num ->
                        DropdownMenuItem(
                            text = { Text("${num.numberE164} — ${num.label}") },
                            onClick = {
                                cliMenuOpen = false
                                scope.launch(Dispatchers.IO) { runCatching { service.switchCli(num.id) } }
                            },
                        )
                    }
                }
            }
        }

        // Dialer or Active Call Card
        Card(colors = CardDefaults.cardColors(containerColor = Color.White), shape = RoundedCornerShape(16.dp)) {
            Column(modifier = Modifier.padding(16.dp).fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                when (state.callPhase) {
                    CallPhase.IDLE -> {
                        OutlinedTextField(
                            value = target,
                            onValueChange = { target = it },
                            label = { Text("Extension or +91 Number") },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth(),
                        )
                        val cleanedTarget = target.trim().replace(Regex("[\\s\\-().]"), "").removePrefix("+91").removePrefix("+")
                        val isEmergency = cleanedTarget in setOf("112", "911", "100", "101", "102", "108", "999")
                        if (isEmergency) {
                            Card(
                                colors = CardDefaults.cardColors(containerColor = Color(0xFFFEF2F2)),
                                shape = RoundedCornerShape(12.dp),
                                modifier = Modifier.fillMaxWidth(),
                            ) {
                                Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                    Text(
                                        "Emergency Calling Unavailable over Wi-Fi VoIP",
                                        fontSize = 12.sp,
                                        fontWeight = FontWeight.Bold,
                                        color = Color(0xFF991B1B),
                                    )
                                    Text(
                                        "Dial $cleanedTarget using your phone's native cellular dialer.",
                                        fontSize = 11.sp,
                                        color = Color(0xFF7F1D1D),
                                    )
                                    Button(
                                        onClick = {
                                            val dialIntent = Intent(Intent.ACTION_DIAL, Uri.parse("tel:$cleanedTarget"))
                                            dialIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                                            context.startActivity(dialIntent)
                                        },
                                        colors = ButtonDefaults.buttonColors(containerColor = Color(0xFFDC2626)),
                                        modifier = Modifier.fillMaxWidth(),
                                    ) {
                                        Text("Open Native Dialer ($cleanedTarget)")
                                    }
                                }
                            }
                        } else {
                            route?.let { r ->
                                val label = when {
                                    r.routeDecision == "ROUTE_FREE_IP" && r.ipOnline == false && r.fallbackNumber.isNotBlank() ->
                                        "Failover → ${r.fallbackNumber}"
                                    r.routeDecision == "ROUTE_FREE_IP" -> "Free IP ₹0"
                                    r.routeDecision == "ROUTE_BLOCKED_PSTN" -> "Blocked (Guardrail)"
                                    else -> "Carrier (₹${r.costPerMinInr}/min sim)"
                                }
                                Text(label, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = Color(0xFF047857))
                            }
                        }
                        Button(
                            onClick = { service.placeCall(target) },
                            enabled = target.isNotBlank() && !isEmergency && state.regStatus == "REGISTERED",
                            colors = ButtonDefaults.buttonColors(containerColor = Color(0xFF059669)),
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Text("Call Now")
                        }
                        Text(
                            "No 112 emergency calling over Wi-Fi VoIP.",
                            fontSize = 10.sp,
                            color = Color(0xFF64748B),
                        )
                    }

                    CallPhase.INCOMING -> {
                        Text("Incoming Call from ${state.remoteParty}", fontWeight = FontWeight.Bold, fontSize = 18.sp)
                        Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                            Button(
                                onClick = { service.answerIncoming() },
                                colors = ButtonDefaults.buttonColors(containerColor = Color(0xFF059669)),
                                modifier = Modifier.weight(1f),
                            ) { Text("Answer") }
                            Button(
                                onClick = { service.declineIncoming() },
                                colors = ButtonDefaults.buttonColors(containerColor = Color(0xFFDC2626)),
                                modifier = Modifier.weight(1f),
                            ) { Text("Decline") }
                        }
                    }

                    CallPhase.OUTGOING, CallPhase.ESTABLISHED -> {
                        Text(
                            if (state.callPhase == CallPhase.OUTGOING) "Calling ${state.remoteParty}…" else "Connected: ${state.remoteParty} (${state.durationSec}s)",
                            fontWeight = FontWeight.Bold,
                            fontSize = 18.sp,
                        )
                        Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            OutlinedButton(onClick = { service.toggleMute() }, modifier = Modifier.weight(1f)) {
                                Text(if (state.isMuted) "Unmute" else "Mute")
                            }
                            OutlinedButton(onClick = { service.toggleSpeaker() }, modifier = Modifier.weight(1f)) {
                                Text(if (state.isSpeaker) "Earpiece" else "Speaker")
                            }
                        }
                        Button(
                            onClick = { service.hangupCall() },
                            colors = ButtonDefaults.buttonColors(containerColor = Color(0xFFDC2626)),
                            modifier = Modifier.fillMaxWidth(),
                        ) { Text("Hangup") }
                    }
                }
            }
        }

        // Live WebRTC Telemetry
        Card(colors = CardDefaults.cardColors(containerColor = Color.White), shape = RoundedCornerShape(16.dp)) {
            Column(modifier = Modifier.padding(16.dp).fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text("LIVE WEBRTC TELEMETRY", fontSize = 11.sp, fontWeight = FontWeight.SemiBold, color = Color(0xFF64748B))
                val pathLabel = if (state.fsmState == "ARI_RESCUE" || state.activePathTier == "authorized_pstn") {
                    "Backup line connected (ARI Rescue)"
                } else {
                    "Path: ${state.activePathTier} · FSM: ${state.fsmState}"
                }
                Text(
                    pathLabel,
                    fontSize = 12.sp,
                    fontFamily = FontFamily.Monospace,
                    color = if (state.fsmState == "ARI_RESCUE" || state.activePathTier == "authorized_pstn") Color(0xFF9A3412) else Color(0xFF065F46),
                )
                Text(
                    "ICE: ${state.stats.iceState} · Codec: ${state.stats.codec} · RTT: ${state.stats.rttMs ?: "-"} ms",
                    fontSize = 12.sp,
                    fontFamily = FontFamily.Monospace,
                )
                Text(
                    "TX: ${state.stats.packetsSent} pkts · RX: ${state.stats.packetsReceived} pkts · Loss: ${state.stats.packetLossPct}%",
                    fontSize = 12.sp,
                    fontFamily = FontFamily.Monospace,
                )
                Text(state.lastEvent, fontSize = 11.sp, color = Color(0xFF64748B))
            }
        }

        // Gate 6: Authenticated Offline LAN (Zero-Internet P2P)
        OfflineLanCard(service = service, state = state)

        // Phase 15: Background Ring Status Diagnostic Card
        BackgroundRingStatusCard(fcmStatus = state.fcmStatus)

        // Gate 9: Privacy & DPDP Act 2023 Compliance Card
        PrivacyComplianceCard(service = service)

        OutlinedButton(onClick = { service.logout() }, modifier = Modifier.fillMaxWidth()) {
            Text("Sign Out")
        }
    }
}

@Composable
private fun PrivacyComplianceCard(service: CallForegroundService) {
    val scope = rememberCoroutineScope()
    var statusLine by remember { mutableStateOf("Tap below to record consent or check DPDP export.") }
    var busy by remember { mutableStateOf(false) }

    Card(colors = CardDefaults.cardColors(containerColor = Color.White), shape = RoundedCornerShape(16.dp)) {
        Column(modifier = Modifier.padding(16.dp).fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("PRIVACY & DPDP COMPLIANCE", fontSize = 11.sp, fontWeight = FontWeight.SemiBold, color = Color(0xFF64748B))
            Text(
                "Zero SMS OTP · No-CLIR · 112 Blocked on VoIP · DEF-18 IP Audit",
                fontSize = 11.sp,
                color = Color(0xFF065F46),
                fontFamily = FontFamily.Monospace,
            )
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(
                    enabled = !busy,
                    onClick = {
                        busy = true
                        scope.launch {
                            val msg = withContext(Dispatchers.IO) {
                                runCatching {
                                    service.apiClient.recordConsent("2026.1", "emergency_112_disclosure", true)
                                    val count = service.apiClient.getConsents().size
                                    "112 disclosure granted (records=$count)"
                                }.getOrElse { "Error: ${it.message}" }
                            }
                            statusLine = msg
                            busy = false
                        }
                    },
                    modifier = Modifier.weight(1f),
                ) { Text("Grant 112", fontSize = 11.sp) }
                OutlinedButton(
                    enabled = !busy,
                    onClick = {
                        busy = true
                        scope.launch {
                            val msg = withContext(Dispatchers.IO) {
                                runCatching {
                                    service.apiClient.recordConsent("2026.1", "dpdp_data_processing", true)
                                    val count = service.apiClient.getConsents().size
                                    "DPDP notice granted (records=$count)"
                                }.getOrElse { "Error: ${it.message}" }
                            }
                            statusLine = msg
                            busy = false
                        }
                    },
                    modifier = Modifier.weight(1f),
                ) { Text("Grant DPDP", fontSize = 11.sp) }
            }
            Button(
                enabled = !busy,
                onClick = {
                    busy = true
                    scope.launch {
                        val msg = withContext(Dispatchers.IO) {
                            runCatching {
                                val s = service.apiClient.exportMyDataSummary()
                                "Export OK: acct=${s.accountCode} cdrs=${s.cdrsCount} orig_ip=${s.origIpCount} consents=${s.consentsCount}"
                            }.getOrElse { "Error: ${it.message}" }
                        }
                        statusLine = msg
                        busy = false
                    }
                },
                colors = ButtonDefaults.buttonColors(containerColor = Color(0xFF2563EB)),
                modifier = Modifier.fillMaxWidth(),
            ) { Text("Export My Data (DPDP)") }
            Text(statusLine, fontSize = 11.sp, color = Color(0xFF475569))
        }
    }
}

@Composable
private fun OfflineLanCard(service: CallForegroundService, state: PhoneUiState) {
    var pairingInput by remember { mutableStateOf("") }

    Card(colors = CardDefaults.cardColors(containerColor = Color.White), shape = RoundedCornerShape(16.dp)) {
        Column(modifier = Modifier.padding(16.dp).fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("OFFLINE LAN P2P (ZERO INTERNET)", fontSize = 11.sp, fontWeight = FontWeight.SemiBold, color = Color(0xFF64748B))
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(
                    onClick = { if (state.lanActive) service.stopOfflineLan() else service.startOfflineLan() },
                    colors = ButtonDefaults.buttonColors(
                        containerColor = if (state.lanActive) Color(0xFFDC2626) else Color(0xFF059669)
                    ),
                    modifier = Modifier.weight(1f),
                ) {
                    Text(if (state.lanActive) "Stop Offline LAN" else "Start Offline LAN")
                }
            }
            if (state.lanActive) {
                Text(
                    "Peer ID: ${state.lanPeerId} · Port: ${state.lanPort} · Paired: ${state.pairedPeerIds.size}",
                    fontSize = 11.sp,
                    fontFamily = FontFamily.Monospace,
                    color = Color(0xFF065F46),
                )
                if (state.lanPeers.isEmpty()) {
                    Text("Scanning NSD (_callhelper._tcp.) & signed multicast…", fontSize = 11.sp, color = Color(0xFF64748B))
                } else {
                    for (peer in state.lanPeers) {
                        val isPaired = state.pairedPeerIds.contains(peer.peerId)
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.SpaceBetween,
                        ) {
                            Column(modifier = Modifier.weight(1f)) {
                                Text("${peer.name} ${if (isPaired) "✓" else ""}", fontWeight = FontWeight.SemiBold, fontSize = 13.sp)
                                Text("${peer.peerId} · ${peer.source}", fontSize = 10.sp, fontFamily = FontFamily.Monospace, color = Color(0xFF64748B))
                            }
                            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                                if (!isPaired) {
                                    OutlinedButton(onClick = { service.pairLanPeer(peer.peerId, peer.pubkeyB64, peer.name) }) {
                                        Text("Pair", fontSize = 11.sp)
                                    }
                                }
                                Button(
                                    onClick = { service.placeOfflineLanCall(peer) },
                                    colors = ButtonDefaults.buttonColors(containerColor = Color(0xFF059669)),
                                ) { Text("Call", fontSize = 11.sp) }
                            }
                        }
                    }
                }
                OutlinedTextField(
                    value = pairingInput,
                    onValueChange = { pairingInput = it },
                    label = { Text("Paste callhelper-lan://pair URI") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                OutlinedButton(
                    onClick = {
                        LanCrypto.parsePairingUri(pairingInput)?.let { p ->
                            service.pairLanPeer(p.peerId, p.pubkeyB64, p.name)
                            pairingInput = ""
                        }
                    },
                    enabled = pairingInput.isNotBlank(),
                    modifier = Modifier.fillMaxWidth(),
                ) { Text("Pair from URI") }
                if (state.callPhase == CallPhase.ESTABLISHED && !state.isLoggedIn) {
                    Text(
                        "LAN Call: ${state.stats.iceState} · ${state.stats.codec} · TX ${state.stats.packetsSent} / RX ${state.stats.packetsReceived}",
                        fontSize = 11.sp,
                        fontFamily = FontFamily.Monospace,
                    )
                    Button(
                        onClick = { service.hangupCall() },
                        colors = ButtonDefaults.buttonColors(containerColor = Color(0xFFDC2626)),
                        modifier = Modifier.fillMaxWidth(),
                    ) { Text("Hangup LAN Call") }
                }
            }
        }
    }
}

@Composable
private fun BackgroundRingStatusCard(fcmStatus: String) {
    val context = LocalContext.current
    val notifGranted = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
        ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED
    } else {
        true
    }
    val fsiGranted = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
        val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.canUseFullScreenIntent()
    } else {
        true
    }
    val pm = context.getSystemService(Context.POWER_SERVICE) as PowerManager
    val batteryUnrestricted = pm.isIgnoringBatteryOptimizations(context.packageName)

    Card(colors = CardDefaults.cardColors(containerColor = Color.White), shape = RoundedCornerShape(16.dp)) {
        Column(modifier = Modifier.padding(16.dp).fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Text("BACKGROUND RING STATUS", fontSize = 11.sp, fontWeight = FontWeight.SemiBold, color = Color(0xFF64748B))
            Text("Push Engine: $fcmStatus", fontSize = 12.sp, color = Color(0xFF0F172A))
            Text(
                "POST_NOTIFICATIONS: ${if (notifGranted) "Granted" else "Missing"}",
                fontSize = 12.sp,
                color = if (notifGranted) Color(0xFF065F46) else Color(0xFFB45309),
            )
            Text(
                "USE_FULL_SCREEN_INTENT: ${if (fsiGranted) "Granted" else "Missing"}",
                fontSize = 12.sp,
                color = if (fsiGranted) Color(0xFF065F46) else Color(0xFFB45309),
            )
            Text(
                "Battery Optimization: ${if (batteryUnrestricted) "Unrestricted" else "Restricted (may delay Doze wake)"}",
                fontSize = 12.sp,
                color = if (batteryUnrestricted) Color(0xFF065F46) else Color(0xFFB45309),
            )
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE && !fsiGranted) {
                OutlinedButton(
                    onClick = {
                        runCatching {
                            context.startActivity(
                                Intent(Settings.ACTION_MANAGE_APP_USE_FULL_SCREEN_INTENT).apply {
                                    data = Uri.parse("package:${context.packageName}")
                                }
                            )
                        }
                    },
                    modifier = Modifier.fillMaxWidth(),
                ) { Text("Enable Full-Screen Ring Permission") }
            }
            if (!batteryUnrestricted) {
                OutlinedButton(
                    onClick = {
                        runCatching {
                            context.startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
                        }
                    },
                    modifier = Modifier.fillMaxWidth(),
                ) { Text("Open Battery Optimization Settings") }
            }
            Text(
                "Xiaomi/POCO MIUI/HyperOS hint: enable Autostart and set Battery saver → No restrictions in App Info to prevent OEM background killers from delaying FCM wake-up.",
                fontSize = 11.sp,
                color = Color(0xFF64748B),
            )
        }
    }
}
