package com.callhelper.telecom

import android.content.ComponentName
import android.content.Context
import android.os.Bundle
import android.telecom.PhoneAccountHandle
import android.telecom.TelecomManager
import com.google.firebase.messaging.FirebaseMessagingService
import com.google.firebase.messaging.RemoteMessage

/**
 * High-priority data-only FCM wake-up handler for locked / Doze-mode SIM-less Android devices.
 *
 * NOTE: Server MUST send a *data-only* FCM message with priority="high" (NO notification block)
 * so Android wakes the app immediately to call TelecomManager.addNewIncomingCall() and ring
 * the lock screen natively — works purely over Wi-Fi with no SIM card.
 */
class CallHelperFirebaseMessagingService : FirebaseMessagingService() {

    override fun onMessageReceived(remoteMessage: RemoteMessage) {
        val data = remoteMessage.data
        if (data["type"] != "INCOMING_CALL") return

        val telecomManager = getSystemService(Context.TELECOM_SERVICE) as TelecomManager
        val handle = PhoneAccountHandle(
            ComponentName(this, CallHelperConnectionService::class.java),
            "callhelper-wifi-account"
        )

        val extras = Bundle().apply {
            putString("call_id", data["call_id"] ?: "")
            putString("caller_name", data["caller_name"] ?: "Call_Helper User")
            putString("caller_uri", data["caller_uri"] ?: "sip:unknown@callhelper.local")
            putString("route_tier", data["route_tier"] ?: "TIER_2_FREE_IP_ENUM")
        }

        // Triggers CallHelperConnectionService.onCreateIncomingConnection() -> native full-screen ring
        telecomManager.addNewIncomingCall(handle, extras)
    }

    override fun onNewToken(token: String) {
        // TODO: Register FCM push token with control-api linked to subscriber Ed25519 device key
    }
}
