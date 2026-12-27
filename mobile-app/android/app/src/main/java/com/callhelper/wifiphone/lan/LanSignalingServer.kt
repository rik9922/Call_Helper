package com.callhelper.wifiphone.lan

import android.content.Context
import android.util.Log
import com.callhelper.wifiphone.net.KeystoreEd25519
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import org.json.JSONObject
import java.io.BufferedInputStream
import java.io.OutputStream
import java.net.ServerSocket
import java.net.Socket
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Gate 6 (DEF-10 + DEF-12): Embedded local HTTP/1.1 signaling server for direct Offline LAN calls.
 * Verifies Ed25519 signature + DTLS fingerprint + nonce replay + 30 s timestamp window on every
 * POST /signal/offer before waking WebRtcAudioEngine; rejects attacks with HTTP 403.
 */
class LanSignalingServer(
    private val context: Context,
    private val displayName: String,
    private val scope: CoroutineScope,
    private val preferredPort: Int = 8768,
    private val requirePaired: Boolean = false,
    private val onVerifiedOffer: suspend (JSONObject) -> JSONObject,
) {
    private val seenNonces = ConcurrentHashMap<String, Long>()
    private val running = AtomicBoolean(false)
    private var serverSocket: ServerSocket? = null
    var boundPort: Int = 0
        private set

    fun start(): Int {
        if (running.get()) return boundPort
        val ss = runCatching { ServerSocket(preferredPort) }.getOrElse { ServerSocket(0) }
        serverSocket = ss
        boundPort = ss.localPort
        running.set(true)
        scope.launch(Dispatchers.IO) {
            Log.i(TAG, "LanSignalingServer listening on 0.0.0.0:$boundPort")
            while (running.get()) {
                val client = runCatching { ss.accept() }.getOrNull() ?: break
                launch(Dispatchers.IO) { handleClient(client) }
            }
        }
        return boundPort
    }

    private suspend fun handleClient(sock: Socket) {
        sock.use { s ->
            s.soTimeout = 10_000
            val inp = BufferedInputStream(s.getInputStream())
            val out = s.getOutputStream()
            val req = readHttpRequest(inp) ?: return
            when {
                req.method == "GET" && req.path == "/qr-card" -> {
                    val peerId = KeystoreEd25519.peerIdHex16(context)
                    val pub = KeystoreEd25519.publicKeyBase64(context)
                    val ip = LanDiscoveryManager.localLanIp()
                    val card = JSONObject()
                        .put("name", displayName)
                        .put("peer_id", peerId)
                        .put("pubkey_b64", pub)
                        .put("pubkey_sha256", peerId)
                        .put("ip", ip)
                        .put("port", boundPort)
                        .put("pairing_uri", LanCrypto.buildPairingUri(peerId, pub, displayName, ip, boundPort, "http"))
                        .put("mode", "offline-lan-ed25519-dtls-srtp")
                    writeJson(out, 200, "OK", card)
                }
                req.method == "POST" && req.path.startsWith("/signal/offer") -> {
                    val body = runCatching { JSONObject(req.body) }.getOrNull()
                    if (body == null) {
                        writeJson(out, 400, "Bad Request", JSONObject().put("error", "INVALID_JSON"))
                        return
                    }
                    val trusted = PairedPeerStore.getAllKeys(context)
                    val res = LanCrypto.verifyEnvelope(body, seenNonces, trusted, requirePaired)
                    if (!res.ok) {
                        Log.w(TAG, "LAN_REJECTED code=${res.code}")
                        writeJson(out, 403, "Forbidden", JSONObject().put("error", res.code))
                        return
                    }
                    Log.i(TAG, "LAN_OFFER_VERIFIED peerId=${body.optString("peer_id")} callId=${body.optString("call_id")}")
                    val ans = runCatching { onVerifiedOffer(body) }.getOrElse { err ->
                        Log.e(TAG, "Offer handling error: ${err.message}")
                        writeJson(out, 500, "Internal Server Error", JSONObject().put("error", err.message ?: "error"))
                        return
                    }
                    writeJson(out, 200, "OK", ans)
                }
                else -> writeJson(out, 404, "Not Found", JSONObject().put("error", "not_found"))
            }
        }
    }

    private data class HttpReq(val method: String, val path: String, val body: String)

    private fun readHttpRequest(inp: BufferedInputStream): HttpReq? {
        val headerBuf = StringBuilder()
        var contentLength = 0
        while (true) {
            val line = readLine(inp) ?: return null
            if (line.isEmpty()) break
            headerBuf.append(line).append('\n')
            if (line.startsWith("Content-Length:", ignoreCase = true)) {
                contentLength = line.substringAfter(':').trim().toIntOrNull() ?: 0
            }
        }
        val lines = headerBuf.toString().lines().filter { it.isNotBlank() }
        if (lines.isEmpty()) return null
        val parts = lines[0].split(' ')
        if (parts.size < 2) return null
        val bodyBytes = if (contentLength in 1..262_144) {
            val b = ByteArray(contentLength)
            var off = 0
            while (off < contentLength) {
                val n = inp.read(b, off, contentLength - off)
                if (n <= 0) break
                off += n
            }
            b.copyOf(off)
        } else {
            ByteArray(0)
        }
        return HttpReq(parts[0].uppercase(), parts[1], String(bodyBytes, Charsets.UTF_8))
    }

    private fun readLine(inp: BufferedInputStream): String? {
        val sb = StringBuilder()
        while (true) {
            val c = inp.read()
            if (c == -1) return if (sb.isEmpty()) null else sb.toString()
            if (c == '\n'.code) return sb.toString().trimEnd('\r')
            if (sb.length < 16_384) sb.append(c.toChar())
        }
    }

    private fun writeJson(out: OutputStream, status: Int, reason: String, json: JSONObject) {
        val bytes = json.toString().toByteArray(Charsets.UTF_8)
        val hdr = "HTTP/1.1 $status $reason\r\nContent-Type: application/json\r\nContent-Length: ${bytes.size}\r\nConnection: close\r\n\r\n"
        out.write(hdr.toByteArray(Charsets.UTF_8))
        out.write(bytes)
        out.flush()
    }

    fun stop() {
        running.set(false)
        runCatching { serverSocket?.close() }
        serverSocket = null
        boundPort = 0
    }

    companion object {
        private const val TAG = "LanSignalServer"
    }
}
