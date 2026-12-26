package com.callhelper.wifiphone.telecom

import android.content.Context
import android.os.PowerManager
import android.util.Log
import com.callhelper.wifiphone.BuildConfig
import com.callhelper.wifiphone.net.ControlApiClient
import com.callhelper.wifiphone.net.SecureSessionStore
import com.google.firebase.messaging.FirebaseMessagingService
import com.google.firebase.messaging.RemoteMessage
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import java.time.Instant

/**
 * Handles free Firebase Spark FCM data-only messages (zero notification block) so
 * Android always wakes this service in Deep Doze to trigger native CallStyle ringing
 * + Jetpack Core-Telecom + background SIP/WSS registration.
 */
class CallHelperFirebaseMessagingService : FirebaseMessagingService() {

    private val ioScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    override fun onNewToken(token: String) {
        super.onNewToken(token)
        SecureSessionStore.saveFcmToken(applicationContext, token)
        val session = SecureSessionStore.loadSession(applicationContext) ?: return
        val deviceId = SecureSessionStore.getOrCreateDeviceId(applicationContext)
        ioScope.launch {
            runCatching {
                val api = ControlApiClient(session.serverHost).apply { jwtToken = session.jwtToken }
                api.registerPushToken(deviceId, token, BuildConfig.VERSION_NAME)
                Log.i(TAG, "Rotated FCM token registered for device=$deviceId")
            }.onFailure { err ->
                Log.w(TAG, "FCM token upload deferred: ${err.message}")
            }
        }
    }

    override fun onMessageReceived(message: RemoteMessage) {
        val data = message.data
        if (data["type"] != "INCOMING_CALL") return

        val callId = data["call_id"].orEmpty().trim()
        val callerCli = data["caller_cli"].orEmpty().ifBlank { "Unknown" }
        val expiresAtRaw = data["expires_at"].orEmpty()
        val expiresAtMs = runCatching { Instant.parse(expiresAtRaw).toEpochMilli() }
            .getOrDefault(System.currentTimeMillis() + 25_000L)

        if (System.currentTimeMillis() > expiresAtMs) {
            Log.i(TAG, "Dropping stale INCOMING_CALL push callId=$callId")
            return
        }

        val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
        val wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "callhelper:fcm_wakeup")
        wakeLock.acquire(25_000L)
        try {
            Log.i(TAG, "FCM INCOMING_CALL wakeup callId=$callId from=$callerCli")
            FcmWakeupHook.onDataPushWakeup(applicationContext, callId, callerCli, expiresAtMs)
        } catch (err: Exception) {
            Log.e(TAG, "Failed FCM wakeup handoff: ${err.message}")
        } finally {
            if (wakeLock.isHeld) wakeLock.release()
        }
    }

    companion object {
        private const val TAG = "CallHelperFCM"
    }
}
