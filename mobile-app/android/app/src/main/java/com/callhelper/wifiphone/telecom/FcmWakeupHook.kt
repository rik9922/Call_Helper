package com.callhelper.wifiphone.telecom

import android.content.Context
import android.content.Intent

/**
 * Handoff bridge for free Firebase Spark FCM data-only incoming call wake-ups.
 * Invoked by [CallHelperFirebaseMessagingService] when `type == "INCOMING_CALL"`.
 */
object FcmWakeupHook {
    fun onDataPushWakeup(
        context: Context,
        callId: String,
        caller: String,
        expiresAtMs: Long,
    ) {
        val intent = Intent(context, CallForegroundService::class.java).apply {
            action = CallForegroundService.ACTION_FCM_WAKEUP
            putExtra(CallForegroundService.EXTRA_WAKEUP_CALL_ID, callId)
            putExtra(CallForegroundService.EXTRA_WAKEUP_CALLER, caller)
            putExtra(CallForegroundService.EXTRA_WAKEUP_EXPIRES_AT_MS, expiresAtMs)
        }
        context.startForegroundService(intent)
    }
}
