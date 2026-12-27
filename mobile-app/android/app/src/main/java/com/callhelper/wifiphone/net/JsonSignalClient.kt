package com.callhelper.wifiphone.net

import android.util.Log
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledFuture
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

/**
 * Gate 5 (ADR-01 / DOC-09 Section 3.1): Unified JSON/WSS Signaling Client.
 * Connects to wss://<host>:8444/api/v1/ws/signal with Authorization: Bearer <jwt>,
 * handles heartbeat ping/pong, exponential backoff reconnect (1s..15s), and
 * immediate forceReconnectNow() on network handoff.
 */
class JsonSignalClient(
    private val signalWssUrl: String,
    private val jwtProvider: () -> String?,
    private val listener: Listener,
) {
    interface Listener {
        fun onSignalStatusChanged(status: String, detail: String)
        fun onSignalMessage(msg: JSONObject)
    }

    private val client = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .build()

    private val scheduler = Executors.newSingleThreadScheduledExecutor()
    private val reconnectAttempt = AtomicInteger(0)

    @Volatile
    private var ws: WebSocket? = null
    @Volatile
    private var closedByUser = false
    @Volatile
    private var pingTask: ScheduledFuture<*>? = null
    @Volatile
    private var reconnectTask: ScheduledFuture<*>? = null

    fun connect() {
        if (signalWssUrl.isBlank()) return
        closedByUser = false
        reconnectTask?.cancel(false)
        openSocket()
    }

    private fun openSocket() {
        if (closedByUser) return
        val jwt = jwtProvider()?.takeIf { it.isNotBlank() }
        if (jwt == null) {
            listener.onSignalStatusChanged("ERROR", "Missing JWT")
            return
        }
        listener.onSignalStatusChanged("CONNECTING", signalWssUrl)
        val req = Request.Builder()
            .url(signalWssUrl)
            .header("Authorization", "Bearer $jwt")
            .build()
        val previous = ws
        ws = null
        previous?.cancel()

        ws = client.newWebSocket(req, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                Log.i(TAG, "SIGNAL_WS open: $signalWssUrl")
                reconnectAttempt.set(0)
                startPingLoop()
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                runCatching {
                    val obj = JSONObject(text)
                    val type = obj.optString("type")
                    if (type == "registered") {
                        Log.i(TAG, "SIGNAL_REGISTERED account=${obj.optString("account_code")}")
                        listener.onSignalStatusChanged("CONNECTED", "JSON/WSS ready")
                    } else if (type != "pong") {
                        listener.onSignalMessage(obj)
                    }
                }.onFailure { err ->
                    Log.w(TAG, "Bad JSON envelope: ${err.message}")
                }
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                if (webSocket !== ws) return
                Log.w(TAG, "SIGNAL_WS failure: ${t.message}")
                stopPingLoop()
                if (!closedByUser) {
                    listener.onSignalStatusChanged("RECONNECTING", t.message ?: "failure")
                    scheduleReconnect()
                }
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                if (webSocket !== ws) return
                stopPingLoop()
                if (!closedByUser) {
                    listener.onSignalStatusChanged("RECONNECTING", reason.ifBlank { "closed($code)" })
                    scheduleReconnect()
                }
            }
        })
    }

    private fun startPingLoop() {
        stopPingLoop()
        pingTask = scheduler.scheduleAtFixedRate({
            sendJson(JSONObject().put("type", "ping").put("version", 1))
        }, 25L, 25L, TimeUnit.SECONDS)
    }

    private fun stopPingLoop() {
        pingTask?.cancel(false)
        pingTask = null
    }

    private fun scheduleReconnect() {
        if (closedByUser) return
        val attempt = reconnectAttempt.getAndIncrement().coerceAtMost(4)
        val delayMs = (1000L shl attempt).coerceAtMost(15_000L)
        reconnectTask?.cancel(false)
        reconnectTask = scheduler.schedule({ openSocket() }, delayMs, TimeUnit.MILLISECONDS)
    }

    fun forceReconnectNow() {
        if (closedByUser || signalWssUrl.isBlank()) return
        reconnectTask?.cancel(false)
        stopPingLoop()
        reconnectAttempt.set(0)
        val old = ws
        ws = null
        old?.close(1000, "network_change")
        scheduler.execute { openSocket() }
    }

    fun sendJson(obj: JSONObject): Boolean = ws?.send(obj.toString()) == true

    fun disconnect() {
        closedByUser = true
        reconnectTask?.cancel(false)
        stopPingLoop()
        val old = ws
        ws = null
        old?.close(1000, "logout")
        listener.onSignalStatusChanged("DISCONNECTED", "Signed out")
        scheduler.shutdownNow()
    }

    companion object {
        private const val TAG = "JsonSignalClient"
    }
}
