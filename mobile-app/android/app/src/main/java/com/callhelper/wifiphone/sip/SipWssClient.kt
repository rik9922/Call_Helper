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
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

/**
 * Lightweight RFC 3261 + RFC 7118 SIP-over-WSS client in pure Kotlin (OkHttp WebSocket).
 * Supports Digest MD5 (qop=auth), OPTIONS keepalives, incoming INVITE -> Answer/Reject/BYE,
 * and outgoing INVITE -> Answer/BYE with X-Caller-ID multi-number support.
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
    }

    private data class DialogState(
        val callId: String,
        val remoteUri: String,
        val remoteTag: String,
        val localTag: String,
        val remoteTarget: String,
        val viaBranchInvite: String,
        val inviteCSeq: String,
        val isIncoming: Boolean,
        val inviteVia: String = "",
        val inviteFrom: String = "",
        val inviteTo: String = "",
    )

    private val client = OkHttpClient.Builder()
        .pingInterval(20, TimeUnit.SECONDS)
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .build()

    // RFC 3261-safe .invalid host (always starts with ALPHA 'a')
    private val contactHost = "a${UUID.randomUUID().toString().replace("-", "").take(11)}.invalid"
    private val contactUri = "<sip:${creds.sipUsername}@$contactHost;transport=ws;ob>"
    private val cseq = AtomicInteger(1)
    private val regCallId = "reg-${UUID.randomUUID().toString().take(12)}"
    private val regFromTag = randomTag()

    @Volatile
    private var ws: WebSocket? = null
    @Volatile
    private var currentDialog: DialogState? = null
    @Volatile
    private var pendingInviteTarget: String? = null
    @Volatile
    private var pendingInviteSdp: String? = null
    @Volatile
    private var pendingInviteCli: String? = null
    @Volatile
    private var pendingInviteCallId: String? = null
    @Volatile
    private var pendingInviteFromTag: String? = null
    @Volatile
    private var closedByUser = false

    fun connect() {
        closedByUser = false
        listener.onRegistrationChanged("CONNECTING", creds.wssUrl)
        val req = Request.Builder()
            .url(creds.wssUrl)
            .header("Sec-WebSocket-Protocol", "sip")
            .build()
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
                Log.w(TAG, "WSS failure: ${t.message}")
                if (!closedByUser) listener.onRegistrationChanged("ERROR", t.message ?: "WSS failure")
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                if (!closedByUser) listener.onRegistrationChanged("DISCONNECTED", reason)
            }
        })
    }

    fun disconnect() {
        closedByUser = true
        ws?.close(1000, "logout")
        ws = null
        currentDialog = null
        listener.onRegistrationChanged("DISCONNECTED", "Signed out")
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
        sb.append("Allow: INVITE,ACK,CANCEL,BYE,OPTIONS\r\n")
        sb.append("Supported: outbound,path\r\n")
        if (authHeader != null) sb.append("Authorization: $authHeader\r\n")
        sb.append("Content-Length: 0\r\n\r\n")
        sendRaw(sb.toString())
    }

    fun placeInvite(target: String, sdpOffer: String, callerCli: String): String {
        val callId = "call-${UUID.randomUUID().toString().replace("-", "").take(16)}"
        val fromTag = randomTag()
        pendingInviteTarget = target
        pendingInviteSdp = sdpOffer
        pendingInviteCli = callerCli
        pendingInviteCallId = callId
        pendingInviteFromTag = fromTag
        sendInvite(callId, fromTag, target, sdpOffer, callerCli, authHeader = null)
        return callId
    }

    private fun sendInvite(
        callId: String,
        fromTag: String,
        target: String,
        sdpOffer: String,
        callerCli: String,
        authHeader: String?,
    ) {
        val clean = target.trim().replace(" ", "").replace("-", "")
        val reqUri = if (clean.startsWith("sip:")) clean else "sip:$clean@${creds.sipDomain}"
        val seq = cseq.getAndIncrement()
        val branch = newBranch()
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
        sb.append("Allow: INVITE,ACK,CANCEL,BYE,OPTIONS\r\n")
        if (authHeader != null) sb.append("Authorization: $authHeader\r\n")
        sb.append("Content-Type: application/sdp\r\n")
        sb.append("Content-Length: ${bodyBytes.size}\r\n\r\n")
        sb.append(sdpOffer)
        sendRaw(sb.toString())
    }

    fun answerIncoming(callId: String, sdpAnswer: String) {
        val dlg = currentDialog ?: return
        if (dlg.callId != callId) return
        val bytes = sdpAnswer.toByteArray(Charsets.UTF_8)
        val sb = StringBuilder()
        sb.append("SIP/2.0 200 OK\r\n")
        sb.append("Via: ${dlg.inviteVia}\r\n")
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
        sendResponse(486, "Busy Here", dlg.inviteVia, dlg.inviteFrom, addTag(dlg.inviteTo, dlg.localTag), dlg.callId, dlg.inviteCSeq)
        currentDialog = null
        listener.onCallEnded(callId, "Declined")
    }

    fun hangup() {
        val dlg = currentDialog ?: run {
            pendingInviteCallId?.let { listener.onCallEnded(it, "Cancelled") }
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
        sb.append("From: $fromHdr\r\n")
        sb.append("To: $toHdr\r\n")
        sb.append("Call-ID: ${dlg.callId}\r\n")
        sb.append("CSeq: $seq BYE\r\n")
        sb.append("Content-Length: 0\r\n\r\n")
        sendRaw(sb.toString())
        val endedId = dlg.callId
        currentDialog = null
        listener.onCallEnded(endedId, "Hangup")
    }

    private fun handleMessage(msg: SipMessage) {
        if (msg.isRequest) {
            when (msg.method) {
                "OPTIONS" -> {
                    val toHdr = addTag(msg.header("To"), randomTag())
                    sendResponse(200, "OK", msg.header("Via"), msg.header("From"), toHdr, msg.header("Call-ID"), msg.header("CSeq"))
                }
                "INVITE" -> {
                    val callId = msg.header("Call-ID")
                    val fromHdr = msg.header("From")
                    val toHdr = msg.header("To")
                    val via = msg.header("Via")
                    val cseqHdr = msg.header("CSeq")
                    val localTag = randomTag()
                    val remoteContact = extractUri(msg.header("Contact")).ifBlank { extractUri(fromHdr) }
                    val remoteTag = extractTag(fromHdr)
                    val fromParty = extractDisplayOrUser(fromHdr)

                    // Send 100 Trying + 180 Ringing immediately
                    sendResponse(100, "Trying", via, fromHdr, toHdr, callId, cseqHdr)
                    sendResponse(180, "Ringing", via, fromHdr, addTag(toHdr, localTag), callId, cseqHdr)

                    currentDialog = DialogState(
                        callId = callId,
                        remoteUri = extractUri(fromHdr),
                        remoteTag = remoteTag,
                        localTag = localTag,
                        remoteTarget = remoteContact,
                        viaBranchInvite = "",
                        inviteCSeq = cseqHdr,
                        isIncoming = true,
                        inviteVia = via,
                        inviteFrom = fromHdr,
                        inviteTo = toHdr,
                    )
                    listener.onIncomingInvite(callId, fromParty, msg.body)
                }
                "ACK" -> {
                    Log.d(TAG, "ACK received for ${msg.header("Call-ID")}")
                }
                "BYE", "CANCEL" -> {
                    val callId = msg.header("Call-ID")
                    sendResponse(200, "OK", msg.header("Via"), msg.header("From"), msg.header("To"), callId, msg.header("CSeq"))
                    if (currentDialog?.callId == callId) currentDialog = null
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
                200 -> listener.onRegistrationChanged("REGISTERED", "Registered ${creds.sipUsername}")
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
                    val target = pendingInviteTarget ?: return
                    val sdp = pendingInviteSdp ?: return
                    val cli = pendingInviteCli.orEmpty()
                    val fromTag = pendingInviteFromTag ?: return
                    val reqUri = if (target.startsWith("sip:")) target else "sip:${target.replace(" ", "").replace("-", "")}@${creds.sipDomain}"
                    // Send ACK for the 401 first
                    sendAckForError(reqUri, msg)
                    val chal = msg.header(if (code == 401) "WWW-Authenticate" else "Proxy-Authenticate")
                    val auth = buildDigestAuth("INVITE", reqUri, chal)
                    if (auth != null) sendInvite(callId, fromTag, target, sdp, cli, auth)
                }
                200 -> {
                    val remoteContact = extractUri(msg.header("Contact")).ifBlank { extractUri(msg.header("To")) }
                    val remoteTag = extractTag(msg.header("To"))
                    val localTag = extractTag(msg.header("From"))
                    currentDialog = DialogState(
                        callId = callId,
                        remoteUri = extractUri(msg.header("To")),
                        remoteTag = remoteTag,
                        localTag = localTag,
                        remoteTarget = remoteContact,
                        viaBranchInvite = "",
                        inviteCSeq = cseqHdr,
                        isIncoming = false,
                    )
                    // Send ACK to complete INVITE transaction
                    val seqNum = cseqHdr.split(" ").firstOrNull() ?: "1"
                    val sb = StringBuilder()
                    sb.append("ACK $remoteContact SIP/2.0\r\n")
                    sb.append("Via: SIP/2.0/WSS $contactHost;branch=${newBranch()}\r\n")
                    sb.append("Max-Forwards: 70\r\n")
                    sb.append("From: ${msg.header("From")}\r\n")
                    sb.append("To: ${msg.header("To")}\r\n")
                    sb.append("Call-ID: $callId\r\n")
                    sb.append("CSeq: $seqNum ACK\r\n")
                    sb.append("Content-Length: 0\r\n\r\n")
                    sendRaw(sb.toString())
                    listener.onOutgoingAnswered(callId, msg.body)
                }
                else -> if (code >= 400) {
                    val reqUri = extractUri(msg.header("To"))
                    sendAckForError(reqUri, msg)
                    currentDialog = null
                    listener.onCallEnded(callId, "SIP $code")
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

    private fun sendResponse(code: Int, reason: String, via: String, from: String, to: String, callId: String, cseqHdr: String) {
        val sb = StringBuilder()
        sb.append("SIP/2.0 $code $reason\r\n")
        sb.append("Via: $via\r\n")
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
            val nc = "00000001"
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
