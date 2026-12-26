package com.callhelper.telecom

import android.net.Uri
import android.telecom.Connection
import android.telecom.ConnectionRequest
import android.telecom.ConnectionService
import android.telecom.DisconnectCause
import android.telecom.PhoneAccountHandle
import android.telecom.TelecomManager

/**
 * Android self-managed ConnectionService for SIM-less Wi-Fi-first calls.
 * Integrates incoming/outgoing WebRTC calls into Android's native Telecom UI,
 * lock-screen ringing, audio routing (speaker/Bluetooth), and Do Not Disturb rules.
 */
class CallHelperConnectionService : ConnectionService() {

    override fun onCreateIncomingConnection(
        connectionManagerPhoneAccount: PhoneAccountHandle?,
        request: ConnectionRequest
    ): Connection {
        val extras = request.extras
        val callId = extras?.getString("call_id") ?: "unknown"
        val callerName = extras?.getString("caller_name") ?: "Incoming Call"
        val callerUri = extras?.getString("caller_uri") ?: "sip:unknown@callhelper.local"

        return CallHelperConnection(callId).apply {
            connectionProperties = Connection.PROPERTY_SELF_MANAGED
            connectionCapabilities = Connection.CAPABILITY_HOLD or Connection.CAPABILITY_MUTE
            setCallerDisplayName(callerName, TelecomManager.PRESENTATION_ALLOWED)
            setAddress(Uri.parse(callerUri), TelecomManager.PRESENTATION_ALLOWED)
            setRinging()
            // Emit event to React Native / SIP.js layer to prepare WebRTC session
        }
    }

    override fun onCreateOutgoingConnection(
        connectionManagerPhoneAccount: PhoneAccountHandle?,
        request: ConnectionRequest
    ): Connection {
        val callId = request.extras?.getString("call_id") ?: "out-${System.currentTimeMillis()}"
        return CallHelperConnection(callId).apply {
            connectionProperties = Connection.PROPERTY_SELF_MANAGED
            connectionCapabilities = Connection.CAPABILITY_HOLD or Connection.CAPABILITY_MUTE
            setDialing()
        }
    }
}

class CallHelperConnection(private val callId: String) : Connection() {

    override fun onAnswer() {
        setActive()
        // TODO: Forward accept event to SIP.js / react-native-webrtc Invitation.accept()
    }

    override fun onReject() {
        setDisconnected(DisconnectCause(DisconnectCause.REJECTED))
        destroy()
        // TODO: Forward reject event to SIP.js Invitation.reject()
    }

    override fun onDisconnect() {
        setDisconnected(DisconnectCause(DisconnectCause.LOCAL))
        destroy()
        // TODO: Forward hangup event to SIP.js Session.bye()
    }

    override fun onHold() {
        setOnHold()
        // TODO: Trigger SIP re-INVITE hold=true
    }

    override fun onUnhold() {
        setActive()
        // TODO: Trigger SIP re-INVITE hold=false
    }

    override fun onAbort() {
        setDisconnected(DisconnectCause(DisconnectCause.CANCELED))
        destroy()
    }
}
