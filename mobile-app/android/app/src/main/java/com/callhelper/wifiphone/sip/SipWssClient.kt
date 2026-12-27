package com.callhelper.wifiphone.sip

import android.util.Log
import com.callhelper.wifiphone.net.SipCredentials
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.UUID
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledFuture
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

/**
 * Hardened RFC 3261 + RFC 3327 (Path/Record-Route) + RFC 7118 SIP-over-WSS client in pure Kotlin.
 * Gate 5 (DEF-06) upgrades:
 *   - Record-Route / Route sets for Kamailio :8443 WSS proxying
 *   - Real RFC 3261 CANCEL on early outgoing hangup (stops remote ringing <1 s)
 *   - Periodic REGISTER refresh (210 s before expires=300)
 *   - Exponential backoff WSS reconnect (1s..15s) + immediate forceReconnectNow()
 *   - In-dialog re-INVITE send/receive for WebRTC ICE restart
 *   - Incrementing digest `nc` counter per nonce
 */
class SipWssClient(
    private val creds: SipCredentials,
    private val listener: Listener,
) {
    interface Listener {
        fun onRegistrationChanged(status: String, detail: String)
        fun onIncomingInvite(callId: String, fromParty: String, sdpOffer: String)
        fun onOutgoingAnswered(callId: String, sdpAnswer: String)
        fun onCallEnded(callId: String, reason: String)
        fun onIncomingReInvite(callId: String, sdpOffer: String) {}
        fun onReInviteAnswered(callId: String, sdpAnswer: String) {}
    }

    private data class SipMessage(
        val startLine: String,
        val headers: Map<String, List<String>>,
        val body: String,
    ) {
        val isRequest: Boolean get() = !startLine.startsWith("SIP/2.0")
        val statusCode: Int get() = if (isRequest) 0 else startLine.split(" ").getOrNull(1)?.toIntOrNull() ?: 0
        val method: String get() = if (isRequest) startLine.split(" ").firstOrNull().orEmpty() else ""
        fun header(name: String): String =
            headers.entries.firstOrNull { it.key.equals(name, ignoreCase = true) }?.value?.firstOrNull().orEmpty()
        fun allHeaders(name: String): List<String> =
            headers.entries.filter { it.key.equals(name, ignoreCase = true) }.flatMap { it.value }
    }

    private data class DialogState(
        val callId: String,
        val remoteUri: String,
        val remoteTag: String,
        val localTag: String,
        val remoteTarget: String,
        val inviteCSeq: String,
        val isIncoming: Boolean,
        val inviteVias: List<String> = emptyList(),
        val inviteFrom: String = "",
        val inviteTo: String = "",
        val inviteRecordRoutes: List<String> = emptyList(),
        val routeSet: List<String> = emptyList(),
        val reInviteVias: List<String> = emptyList(),
        val reInviteFrom: String = "",
        val reInviteTo: String = "",
        val reInviteCSeq: String = "",
    )

    private val client = OkHttpClient.Builder()
        .pingInterval(20, TimeUnit.SECONDS)
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .build()

    private val scheduler = Executors.newSingleThreadScheduledExecutor()
    private val reconnectAttempt = AtomicInteger(0)

    // RFC 3261-safe .invalid host (always starts with ALPHA 'a')
    private val contactHost = "a${UUID.randomUUID().toString().replace("-", "").take(11)}.invalid"
    private val contactUri = "<sip:${creds.sipUsername}@$contactHost;transport=ws;ob>"
    private val cseq = AtomicInteger(1)
    private val regCallId = "reg-${UUID.randomUUID().toString().take(12)}"
    private val regFromTag = randomTag()

    // Digest nonce-count tracking
    private var lastNonce: String = ""
    private val nonceCount = AtomicInteger(0)

    @Volatile
    private var ws: WebSocket? = null
    @Volatile
    private var currentDialog: DialogState? = null
    @Volatile
    private var pendingInviteTarget: String? = null
    @Volatile
    private var pendingInviteReqUri: String? = null
    @Volatile
    private var pendingInviteSdp: String? = null
    @Volatile
    private var pendingInviteCli: String? = null
    @Volatile
    private var pendingInviteCallId: String? = null
    @Volatile
    private var pendingInviteFromTag: String? = null
    @Volatile
    private var pendingInviteBranch: String? = null
    @Volatile
    private var pendingInviteCSeq: Int = 0
    @Volatile
    private var pendingInviteAuth: String? = null
    @Volatile
    private var reInviteInFlight: Boolean = false
    @Volatile
    private var reInviteSdp: String? = null
    @Volatile
    private var closedByUser = false
    @Volatile
    private var regRefreshTask: ScheduledFuture<*>? = null
    @Volatile
    private var reconnectTask: ScheduledFuture<*>? = null

    fun connect() {
        closedByUser = false
        reconnectTask?.cancel(false)
        openSocket()
    }

    private fun openSocket() {
        if (closedByUser) return
        listener.onRegistrationChanged("CONNECTING", creds.wssUrl)
        val req = Request.Builder()
            .url(creds.wssUrl)
            .header("Sec-WebSocket-Protocol", "sip")
            .build()
        val old = ws
        ws = null
        old?.cancel()

        ws = client.newWebSocket(req, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                Log.i(TAG, "WSS connected: ${creds.wssUrl}")
                sendRegister(authHeader = null)
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                if (text.trim().isEmpty()) return // CRLF keepalive
                val msg = parseSipMessage(text) ?: return
                handleMessage(msg)
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                if (webSocket !== ws) return
                Log.w(TAG, "WSS failure: ${t.message}")
                stopRegRefresh()
                if (!closedByUser) {
                    listener.onRegistrationChanged("ERROR", t.message ?: "WSS failure")
                    scheduleReconnect()
                }
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                if (webSocket !== ws) return
                stopRegRefresh()
                if (!closedByUser) {
                    listener.onRegistrationChanged("DISCONNECTED", reason)
                    scheduleReconnect()
                }
            }
        })
    }

    private fun scheduleRegRefresh() {
        stopRegRefresh()
        regRefreshTask = scheduler.scheduleAtFixedRate({
            if (!closedByUser && ws != null) {
                Log.d(TAG, "Sending periodic REGISTER refresh (210s)")
                sendRegister(authHeader = null)
            }
        }, 210L, 210L, TimeUnit.SECONDS)
    }

    private fun stopRegRefresh() {
        regRefreshTask?.cancel(false)
        regRefreshTask = null
    }

    private fun scheduleReconnect() {
        if (closedByUser) return
        val attempt = reconnectAttempt.getAndIncrement().coerceAtMost(4)
        val delayMs = (1000L shl attempt).coerceAtMost(15_000L)
        reconnectTask?.cancel(false)
        Log.i(TAG, "Scheduling WSS reconnect in ${delayMs}ms (attempt=${attempt + 1})")
        reconnectTask = scheduler.schedule({ openSocket() }, delayMs, TimeUnit.MILLISECONDS)
    }

    fun forceReconnectNow() {
        if (closedByUser) return
        reconnectTask?.cancel(false)
        stopRegRefresh()
        reconnectAttempt.set(0)
        val old = ws
        ws = null
        old?.close(1000, "network_change")
        scheduler.execute { openSocket() }
    }

    fun disconnect() {
        closedByUser = true
        reconnectTask?.cancel(false)
        stopRegRefresh()
        val old = ws
        ws = null
        old?.close(1000, "logout")
        currentDialog = null
        clearPendingInvite()
        reInviteInFlight = false
        reInviteSdp = null
        listener.onRegistrationChanged("DISCONNECTED", "Signed out")
        scheduler.shutdownNow()
    }

    private fun clearPendingInvite() {
        pendingInviteTarget = null
        pendingInviteReqUri = null
        pendingInviteSdp = null
        pendingInviteCli = null
        pendingInviteCallId = null
        pendingInviteFromTag = null
        pendingInviteBranch = null
        pendingInviteCSeq = 0
        pendingInviteAuth = null
    }

    private fun sendRaw(raw: String) {
        ws?.send(raw)
    }

    private fun sendRegister(authHeader: String?) {
        val seq = cseq.getAndIncrement()
        val branch = newBranch()
        val reqUri = "sip:${creds.sipDomain}"
        val sb = StringBuilder()
        sb.append("REGISTER $reqUri SIP/2.0\r\n")
        sb.append("Via: SIP/2.0/WSS $contactHost;branch=$branch\r\n")
        sb.append("Max-Forwards: 70\r\n")
        sb.append("From: <${creds.sipUri}>;tag=$regFromTag\r\n")
        sb.append("To: <${creds.sipUri}>\r\n")
        sb.append("Call-ID: $regCallId\r\n")
        sb.append("CSeq: $seq REGISTER\r\n")
        sb.append("Contact: $contactUri;expires=300\r\n")
        sb.append("Allow: INVITE,ACK,CANCEL,BYE,OPTIONS,UPDATE\r\n")
        sb.append("Supported: outbound,path\r\n")
        if (authHeader != null) sb.append("Authorization: $authHeader\r\n")
        sb.append("Content-Length: 0\r\n\r\n")
        sendRaw(sb.toString())
    }

    fun placeInvite(target: String, sdpOffer: String, callerCli: String): String {
        val callId = "call-${UUID.randomUUID().toString().replace("-", "").take(16)}"
        val fromTag = randomTag()
        val clean = target.trim().replace(" ", "").replace("-", "")
        val reqUri = if (clean.startsWith("sip:")) clean else "sip:$clean@${creds.sipDomain}"
        pendingInviteTarget = target
        pendingInviteReqUri = reqUri
        pendingInviteSdp = sdpOffer
        pendingInviteCli = callerCli
        pendingInviteCallId = callId
        pendingInviteFromTag = fromTag
        pendingInviteAuth = null
        sendInvite(callId, fromTag, reqUri, sdpOffer, callerCli, authHeader = null)
        return callId
    }

    private fun sendInvite(
        callId: String,
        fromTag: String,
        reqUri: String,
        sdpOffer: String,
        callerCli: String,
        authHeader: String?,
    ) {
        val seq = cseq.getAndIncrement()
        val branch = newBranch()
        pendingInviteBranch = branch
        pendingInviteCSeq = seq
        pendingInviteAuth = authHeader
        val bodyBytes = sdpOffer.toByteArray(Charsets.UTF_8)
        val sb = StringBuilder()
        sb.append("INVITE $reqUri SIP/2.0\r\n")
        sb.append("Via: SIP/2.0/WSS $contactHost;branch=$branch\r\n")
        sb.append("Max-Forwards: 70\r\n")
        sb.append("From: \"${creds.sipUsername}\" <${creds.sipUri}>;tag=$fromTag\r\n")
        sb.append("To: <$reqUri>\r\n")
        sb.append("Call-ID: $callId\r\n")
        sb.append("CSeq: $seq INVITE\r\n")
        sb.append("Contact: $contactUri\r\n")
        if (callerCli.isNotBlank()) sb.append("X-Caller-ID: $callerCli\r\n")
        sb.append("Allow: INVITE,ACK,CANCEL,BYE,OPTIONS,UPDATE\r\n")
        if (authHeader != null) sb.append("Authorization: $authHeader\r\n")
        sb.append("Content-Type: application/sdp\r\n")
        sb.append("Content-Length: ${bodyBytes.size}\r\n\r\n")
        sb.append(sdpOffer)
        sendRaw(sb.toString())
    }

    fun sendReInvite(sdpOffer: String, authHeader: String? = null) {
        val dlg = currentDialog ?: return
        reInviteInFlight = true
        reInviteSdp = sdpOffer
        val seq = cseq.getAndIncrement()
        val reqUri = dlg.remoteTarget.ifBlank { dlg.remoteUri }
        val toHdr = if (dlg.isIncoming) dlg.inviteFrom else "<${dlg.remoteUri}>;tag=${dlg.remoteTag}"
        val fromHdr = if (dlg.isIncoming) addTag(dlg.inviteTo, dlg.localTag) else "<${creds.sipUri}>;tag=${dlg.localTag}"
        val bytes = sdpOffer.toByteArray(Charsets.UTF_8)
        val sb = StringBuilder()
        sb.append("INVITE $reqUri SIP/2.0\r\n")
        sb.append("Via: SIP/2.0/WSS $contactHost;branch=${newBranch()}\r\n")
        sb.append("Max-Forwards: 70\r\n")
        for (rt in dlg.routeSet) {
            sb.append("Route: $rt\r\n")
        }
        sb.append("From: $fromHdr\r\n")
        sb.append("To: $toHdr\r\n")
        sb.append("Call-ID: ${dlg.callId}\r\n")
        sb.append("CSeq: $seq INVITE\r\n")
        sb.append("Contact: $contactUri\r\n")
        if (authHeader != null) sb.append("Authorization: $authHeader\r\n")
        sb.append("Content-Type: application/sdp\r\n")
        sb.append("Content-Length: ${bytes.size}\r\n\r\n")
        sb.append(sdpOffer)
        Log.i(TAG, "Sending in-dialog re-INVITE (ICE restart) callId=${dlg.callId}")
        sendRaw(sb.toString())
    }

    fun answerReInvite(callId: String, sdpAnswer: String) {
        val dlg = currentDialog ?: return
        if (dlg.callId != callId || dlg.reInviteCSeq.isBlank()) return
        val bytes = sdpAnswer.toByteArray(Charsets.UTF_8)
        val sb = StringBuilder()
        sb.append("SIP/2.0 200 OK\r\n")
        for (v in dlg.reInviteVias) sb.append("Via: $v\r\n")
        sb.append("From: ${dlg.reInviteFrom}\r\n")
        sb.append("To: ${dlg.reInviteTo}\r\n")
        sb.append("Call-ID: ${dlg.callId}\r\n")
        sb.append("CSeq: ${dlg.reInviteCSeq}\r\n")
        sb.append("Contact: $contactUri\r\n")
        sb.append("Content-Type: application/sdp\r\n")
        sb.append("Content-Length: ${bytes.size}\r\n\r\n")
        sb.append(sdpAnswer)
        sendRaw(sb.toString())
    }

    fun answerIncoming(callId: String, sdpAnswer: String) {
        val dlg = currentDialog ?: return
        if (dlg.callId != callId) return
        val bytes = sdpAnswer.toByteArray(Charsets.UTF_8)
        val sb = StringBuilder()
        sb.append("SIP/2.0 200 OK\r\n")
        for (v in dlg.inviteVias) sb.append("Via: $v\r\n")
        for (rr in dlg.inviteRecordRoutes) {
            sb.append("Record-Route: $rr\r\n")
        }
        sb.append("From: ${dlg.inviteFrom}\r\n")
        sb.append("To: ${addTag(dlg.inviteTo, dlg.localTag)}\r\n")
        sb.append("Call-ID: ${dlg.callId}\r\n")
        sb.append("CSeq: ${dlg.inviteCSeq}\r\n")
        sb.append("Contact: $contactUri\r\n")
        sb.append("Content-Type: application/sdp\r\n")
        sb.append("Content-Length: ${bytes.size}\r\n\r\n")
        sb.append(sdpAnswer)
        sendRaw(sb.toString())
    }

    fun rejectIncoming(callId: String) {
        val dlg = currentDialog ?: return
        if (dlg.callId != callId) return
        sendResponse(
            486, "Busy Here",
            dlg.inviteVias, dlg.inviteFrom, addTag(dlg.inviteTo, dlg.localTag),
            dlg.callId, dlg.inviteCSeq, dlg.inviteRecordRoutes
        )
        currentDialog = null
        listener.onCallEnded(callId, "Declined")
    }

    fun hangup() {
        val dlg = currentDialog
        if (dlg == null) {
            val pCallId = pendingInviteCallId
            val pReqUri = pendingInviteReqUri
            val pBranch = pendingInviteBranch
            val pFromTag = pendingInviteFromTag
            val pSeq = pendingInviteCSeq
            val pAuth = pendingInviteAuth
            if (pCallId != null && pReqUri != null && pBranch != null && pFromTag != null && pSeq > 0) {
                val sb = StringBuilder()
                sb.append("CANCEL $pReqUri SIP/2.0\r\n")
                sb.append("Via: SIP/2.0/WSS $contactHost;branch=$pBranch\r\n")
                sb.append("Max-Forwards: 70\r\n")
                sb.append("From: \"${creds.sipUsername}\" <${creds.sipUri}>;tag=$pFromTag\r\n")
                sb.append("To: <$pReqUri>\r\n")
                sb.append("Call-ID: $pCallId\r\n")
                sb.append("CSeq: $pSeq CANCEL\r\n")
                if (pAuth != null) sb.append("Authorization: $pAuth\r\n")
                sb.append("Content-Length: 0\r\n\r\n")
                Log.i(TAG, "Sending RFC 3261 CANCEL callId=$pCallId cseq=$pSeq")
                sendRaw(sb.toString())
                clearPendingInvite()
                listener.onCallEnded(pCallId, "Cancelled")
            }
            return
        }
        val seq = cseq.getAndIncrement()
        val reqUri = dlg.remoteTarget.ifBlank { dlg.remoteUri }
        val toHdr = if (dlg.isIncoming) dlg.inviteFrom else "<${dlg.remoteUri}>;tag=${dlg.remoteTag}"
        val fromHdr = if (dlg.isIncoming) addTag(dlg.inviteTo, dlg.localTag) else "<${creds.sipUri}>;tag=${dlg.localTag}"
        val sb = StringBuilder()
        sb.append("BYE $reqUri SIP/2.0\r\n")
        sb.append("Via: SIP/2.0/WSS $contactHost;branch=${newBranch()}\r\n")
        sb.append("Max-Forwards: 70\r\n")
        for (rt in dlg.routeSet) {
            sb.append("Route: $rt\r\n")
        }
        sb.append("From: $fromHdr\r\n")
        sb.append("To: $toHdr\r\n")
        sb.append("Call-ID: ${dlg.callId}\r\n")
        sb.append("CSeq: $seq BYE\r\n")
        sb.append("Content-Length: 0\r\n\r\n")
        sendRaw(sb.toString())
        val endedId = dlg.callId
        currentDialog = null
        clearPendingInvite()
        reInviteInFlight = false
        reInviteSdp = null
        listener.onCallEnded(endedId, "Hangup")
    }

    private fun handleMessage(msg: SipMessage) {
        if (msg.isRequest) {
            when (msg.method) {
                "OPTIONS" -> {
                    val toHdr = addTag(msg.header("To"), randomTag())
                    sendResponse(200, "OK", msg.allHeaders("Via"), msg.header("From"), toHdr, msg.header("Call-ID"), msg.header("CSeq"))
                }
                "INVITE" -> {
                    val callId = msg.header("Call-ID")
                    val fromHdr = msg.header("From")
                    val toHdr = msg.header("To")
                    val vias = msg.allHeaders("Via")
                    val cseqHdr = msg.header("CSeq")
                    val existing = currentDialog
                    if (existing != null && existing.callId == callId) {
                        // In-dialog re-INVITE (remote ICE restart / hold)
                        sendResponse(100, "Trying", vias, fromHdr, toHdr, callId, cseqHdr)
                        currentDialog = existing.copy(
                            reInviteVias = vias,
                            reInviteFrom = fromHdr,
                            reInviteTo = toHdr,
                            reInviteCSeq = cseqHdr,
                        )
                        Log.i(TAG, "Incoming in-dialog re-INVITE callId=$callId")
                        listener.onIncomingReInvite(callId, msg.body)
                        return
                    }
                    val localTag = randomTag()
                    val remoteContact = extractUri(msg.header("Contact")).ifBlank { extractUri(fromHdr) }
                    val remoteTag = extractTag(fromHdr)
                    val fromParty = extractDisplayOrUser(fromHdr)
                    val recordRoutes = msg.allHeaders("Record-Route")

                    // Send 100 Trying + 180 Ringing immediately
                    sendResponse(100, "Trying", vias, fromHdr, toHdr, callId, cseqHdr)
                    sendResponse(180, "Ringing", vias, fromHdr, addTag(toHdr, localTag), callId, cseqHdr, recordRoutes)

                    currentDialog = DialogState(
                        callId = callId,
                        remoteUri = extractUri(fromHdr),
                        remoteTag = remoteTag,
                        localTag = localTag,
                        remoteTarget = remoteContact,
                        inviteCSeq = cseqHdr,
                        isIncoming = true,
                        inviteVias = vias,
                        inviteFrom = fromHdr,
                        inviteTo = toHdr,
                        inviteRecordRoutes = recordRoutes,
                        routeSet = recordRoutes,
                    )
                    listener.onIncomingInvite(callId, fromParty, msg.body)
                }
                "ACK" -> {
                    Log.d(TAG, "ACK received for ${msg.header("Call-ID")}")
                }
                "BYE", "CANCEL" -> {
                    val callId = msg.header("Call-ID")
                    sendResponse(200, "OK", msg.allHeaders("Via"), msg.header("From"), msg.header("To"), callId, msg.header("CSeq"))
                    if (currentDialog?.callId == callId) currentDialog = null
                    clearPendingInvite()
                    reInviteInFlight = false
                    reInviteSdp = null
                    listener.onCallEnded(callId, "Remote ${msg.method}")
                }
            }
            return
        }

        // Handle responses
        val cseqHdr = msg.header("CSeq")
        val method = cseqHdr.split(" ").getOrNull(1).orEmpty()
        val code = msg.statusCode
        val callId = msg.header("Call-ID")

        when (method) {
            "REGISTER" -> when (code) {
                200 -> {
                    reconnectAttempt.set(0)
                    scheduleRegRefresh()
                    listener.onRegistrationChanged("REGISTERED", "Registered ${creds.sipUsername}")
                }
                401, 407 -> {
                    val chal = msg.header(if (code == 401) "WWW-Authenticate" else "Proxy-Authenticate")
                    val auth = buildDigestAuth("REGISTER", "sip:${creds.sipDomain}", chal)
                    if (auth != null) sendRegister(auth)
                    else listener.onRegistrationChanged("ERROR", "Unsupported auth challenge")
                }
                else -> if (code >= 400) listener.onRegistrationChanged("ERROR", "REGISTER $code")
            }

            "INVITE" -> when (code) {
                401, 407 -> {
                    val chal = msg.header(if (code == 401) "WWW-Authenticate" else "Proxy-Authenticate")
                    if (reInviteInFlight && currentDialog?.callId == callId) {
                        val reqUri = currentDialog?.remoteTarget.orEmpty().ifBlank { currentDialog?.remoteUri.orEmpty() }
                        sendAckForError(reqUri, msg)
                        val auth = buildDigestAuth("INVITE", reqUri, chal)
                        val sdp = reInviteSdp
                        if (auth != null && sdp != null) sendReInvite(sdp, auth)
                        return
                    }
                    val reqUri = pendingInviteReqUri ?: return
                    val sdp = pendingInviteSdp ?: return
                    val cli = pendingInviteCli.orEmpty()
                    val fromTag = pendingInviteFromTag ?: return
                    sendAckForError(reqUri, msg)
                    val auth = buildDigestAuth("INVITE", reqUri, chal)
                    if (auth != null) sendInvite(callId, fromTag, reqUri, sdp, cli, auth)
                }
                200 -> {
                    val remoteContact = extractUri(msg.header("Contact")).ifBlank { extractUri(msg.header("To")) }
                    val seqNum = cseqHdr.split(" ").firstOrNull() ?: "1"
                    val isReInviteResp = reInviteInFlight && currentDialog?.callId == callId
                    val routeSet = if (isReInviteResp) {
                        currentDialog?.routeSet ?: emptyList()
                    } else {
                        msg.allHeaders("Record-Route").reversed()
                    }
                    if (!isReInviteResp) {
                        currentDialog = DialogState(
                            callId = callId,
                            remoteUri = extractUri(msg.header("To")),
                            remoteTag = extractTag(msg.header("To")),
                            localTag = extractTag(msg.header("From")),
                            remoteTarget = remoteContact,
                            inviteCSeq = cseqHdr,
                            isIncoming = false,
                            routeSet = routeSet,
                        )
                        clearPendingInvite()
                    }
                    val sb = StringBuilder()
                    sb.append("ACK $remoteContact SIP/2.0\r\n")
                    sb.append("Via: SIP/2.0/WSS $contactHost;branch=${newBranch()}\r\n")
                    sb.append("Max-Forwards: 70\r\n")
                    for (rt in routeSet) {
                        sb.append("Route: $rt\r\n")
                    }
                    sb.append("From: ${msg.header("From")}\r\n")
                    sb.append("To: ${msg.header("To")}\r\n")
                    sb.append("Call-ID: $callId\r\n")
                    sb.append("CSeq: $seqNum ACK\r\n")
                    sb.append("Content-Length: 0\r\n\r\n")
                    sendRaw(sb.toString())
                    if (isReInviteResp) {
                        reInviteInFlight = false
                        reInviteSdp = null
                        listener.onReInviteAnswered(callId, msg.body)
                    } else {
                        listener.onOutgoingAnswered(callId, msg.body)
                    }
                }
                else -> if (code >= 400) {
                    val reqUri = extractUri(msg.header("To"))
                    sendAckForError(reqUri, msg)
                    if (reInviteInFlight && currentDialog?.callId == callId) {
                        reInviteInFlight = false
                        reInviteSdp = null
                        Log.w(TAG, "re-INVITE rejected with SIP $code")
                    } else {
                        currentDialog = null
                        clearPendingInvite()
                        listener.onCallEnded(callId, if (code == 487) "Cancelled" else "SIP $code")
                    }
                }
            }
        }
    }

    private fun sendAckForError(reqUri: String, resp: SipMessage) {
        val seqNum = resp.header("CSeq").split(" ").firstOrNull() ?: "1"
        val sb = StringBuilder()
        sb.append("ACK $reqUri SIP/2.0\r\n")
        sb.append("Via: ${resp.header("Via")}\r\n")
        sb.append("Max-Forwards: 70\r\n")
        sb.append("From: ${resp.header("From")}\r\n")
        sb.append("To: ${resp.header("To")}\r\n")
        sb.append("Call-ID: ${resp.header("Call-ID")}\r\n")
        sb.append("CSeq: $seqNum ACK\r\n")
        sb.append("Content-Length: 0\r\n\r\n")
        sendRaw(sb.toString())
    }

    private fun sendResponse(
        code: Int,
        reason: String,
        vias: List<String>,
        from: String,
        to: String,
        callId: String,
        cseqHdr: String,
        recordRoutes: List<String> = emptyList(),
    ) {
        val sb = StringBuilder()
        sb.append("SIP/2.0 $code $reason\r\n")
        for (v in vias) sb.append("Via: $v\r\n")
        for (rr in recordRoutes) {
            sb.append("Record-Route: $rr\r\n")
        }
        sb.append("From: $from\r\n")
        sb.append("To: $to\r\n")
        sb.append("Call-ID: $callId\r\n")
        sb.append("CSeq: $cseqHdr\r\n")
        sb.append("Content-Length: 0\r\n\r\n")
        sendRaw(sb.toString())
    }

    private fun buildDigestAuth(method: String, uri: String, challenge: String): String? {
        val realm = Regex("""realm="([^"]+)"""").find(challenge)?.groupValues?.get(1) ?: return null
        val nonce = Regex("""nonce="([^"]+)"""").find(challenge)?.groupValues?.get(1) ?: return null
        val opaque = Regex("""opaque="([^"]+)"""").find(challenge)?.groupValues?.get(1)
        val hasQopAuth = Regex("""qop="?[^"\s]*auth""").containsMatchIn(challenge)
        val ha1 = md5("${creds.sipUsername}:$realm:${creds.sipPassword}")
        val ha2 = md5("$method:$uri")
        val sb = StringBuilder("Digest username=\"${creds.sipUsername}\", realm=\"$realm\", nonce=\"$nonce\", uri=\"$uri\", algorithm=MD5")
        if (hasQopAuth) {
            val cnonce = randomTag()
            val count = synchronized(this) {
                if (nonce == lastNonce) {
                    nonceCount.incrementAndGet()
                } else {
                    lastNonce = nonce
                    nonceCount.set(1)
                    1
                }
            }
            val nc = "%08x".format(count)
            val resp = md5("$ha1:$nonce:$nc:$cnonce:auth:$ha2")
            sb.append(", response=\"$resp\", qop=auth, nc=$nc, cnonce=\"$cnonce\"")
        } else {
            val resp = md5("$ha1:$nonce:$ha2")
            sb.append(", response=\"$resp\"")
        }
        if (opaque != null) sb.append(", opaque=\"$opaque\"")
        return sb.toString()
    }

    private fun parseSipMessage(raw: String): SipMessage? {
        val sep = raw.indexOf("\r\n\r\n")
        val head = if (sep >= 0) raw.substring(0, sep) else raw
        val body = if (sep >= 0) raw.substring(sep + 4) else ""
        val lines = head.split("\r\n").filter { it.isNotBlank() }
        if (lines.isEmpty()) return null
        val headers = mutableMapOf<String, MutableList<String>>()
        for (line in lines.drop(1)) {
            val idx = line.indexOf(':')
            if (idx <= 0) continue
            val k = line.substring(0, idx).trim()
            val v = line.substring(idx + 1).trim()
            headers.getOrPut(k) { mutableListOf() }.add(v)
        }
        return SipMessage(lines[0], headers, body)
    }

    companion object {
        private const val TAG = "SipWssClient"
        private val rng = SecureRandom()

        private fun newBranch(): String = "z9hG4bK${randomTag()}${randomTag()}"
        private fun randomTag(): String {
            val bytes = ByteArray(5)
            rng.nextBytes(bytes)
            return bytes.joinToString("") { "%02x".format(it) }
        }
        private fun md5(input: String): String =
            MessageDigest.getInstance("MD5").digest(input.toByteArray(Charsets.UTF_8)).joinToString("") { "%02x".format(it) }
        private fun addTag(header: String, tag: String): String =
            if (header.contains(";tag=", ignoreCase = true)) header else "$header;tag=$tag"
        private fun extractTag(header: String): String =
            Regex(""";tag=([^;\s>]+)""", RegexOption.IGNORE_CASE).find(header)?.groupValues?.get(1).orEmpty()
        private fun extractUri(header: String): String =
            Regex("""<([^>]+)>""").find(header)?.groupValues?.get(1)
                ?: header.split(";").firstOrNull()?.trim().orEmpty()
        private fun extractDisplayOrUser(from: String): String {
            val disp = Regex("""^"([^"]+)"""").find(from.trim())?.groupValues?.get(1)
            if (!disp.isNullOrBlank()) return disp
            val uri = extractUri(from)
            return uri.removePrefix("sip:").substringBefore("@").ifBlank { "Caller" }
        }
    }
}
