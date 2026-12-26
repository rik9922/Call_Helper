package com.callhelper.wifiphone.telecom

import android.content.Context
import android.content.Intent

/**
 * Clean hook interface for future free Firebase Spark FCM data-only wake-up push.
 * When deployed publicly outside Wi-Fi LAN, invoke [onDataPushWakeup] from a
 * FirebaseMessagingService when receiving payload `type = "incoming_call"`.
 */
object FcmWakeupHook {
    fun onDataPushWakeup(context: Context, caller: String) {
        val intent = Intent(context, CallForegroundService::class.java).apply {
            putExtra("wakeup_caller", caller)
        }
        context.startForegroundService(intent)
    }
}
