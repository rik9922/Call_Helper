package com.callhelper.wifiphone.telecom

import android.content.Context
import android.net.Uri
import android.util.Log
import androidx.core.telecom.CallAttributesCompat
import androidx.core.telecom.CallControlResult
import androidx.core.telecom.CallControlScope
import androidx.core.telecom.CallsManager
import android.telecom.DisconnectCause
import com.callhelper.wifiphone.CallHelperApp
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch

/**
 * Integrates Jetpack androidx.core:core-telecom (CallsManager) so Android Telecom
 * tracks incoming/outgoing VoIP calls natively (`adb shell dumpsys telecom`).
 */
class CallTelecomManager(private val context: Context) {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private val callsManager: CallsManager
        get() = (context.applicationContext as CallHelperApp).callsManager

    @Volatile
    private var activeCallScope: CallControlScope? = null

    fun registerIncomingCall(
        callerDisplay: String,
        callerAddress: String,
        onAnswer: suspend () -> Unit,
        onDisconnect: suspend () -> Unit,
    ) {
        scope.launch {
            try {
                val uri = Uri.parse("sip:${callerAddress.ifBlank { "unknown" }}@callhelper.local")
                val attrs = CallAttributesCompat(
                    displayName = callerDisplay,
                    address = uri,
                    direction = CallAttributesCompat.DIRECTION_INCOMING,
                    callType = CallAttributesCompat.CALL_TYPE_AUDIO_CALL,
                    callCapabilities = CallAttributesCompat.SUPPORTS_SET_INACTIVE,
                )
                Log.i(TAG, "Adding incoming call to Core-Telecom: $callerDisplay ($uri)")
                callsManager.addCall(
                    callAttributes = attrs,
                    onAnswer = { _ ->
                        Log.i(TAG, "Core-Telecom onAnswer invoked for $callerDisplay")
                        onAnswer()
                    },
                    onDisconnect = { cause ->
                        Log.i(TAG, "Core-Telecom onDisconnect: $cause")
                        onDisconnect()
                    },
                    onSetActive = {
                        Log.i(TAG, "Core-Telecom onSetActive")
                    },
                    onSetInactive = {
                        Log.i(TAG, "Core-Telecom onSetInactive")
                    },
                ) {
                    activeCallScope = this
                    Log.i(TAG, "Core-Telecom CallControlScope active: callId=${getCallId()}")
                }
            } catch (e: Exception) {
                Log.w(TAG, "Core-Telecom addCall warning: ${e.message}")
            }
        }
    }

    fun registerOutgoingCall(
        calleeDisplay: String,
        calleeAddress: String,
        onDisconnect: suspend () -> Unit,
    ) {
        scope.launch {
            try {
                val uri = Uri.parse("sip:${calleeAddress.ifBlank { "unknown" }}@callhelper.local")
                val attrs = CallAttributesCompat(
                    displayName = calleeDisplay,
                    address = uri,
                    direction = CallAttributesCompat.DIRECTION_OUTGOING,
                    callType = CallAttributesCompat.CALL_TYPE_AUDIO_CALL,
                    callCapabilities = CallAttributesCompat.SUPPORTS_SET_INACTIVE,
                )
                Log.i(TAG, "Adding outgoing call to Core-Telecom: $calleeDisplay ($uri)")
                callsManager.addCall(
                    callAttributes = attrs,
                    onAnswer = { _ -> },
                    onDisconnect = { cause ->
                        Log.i(TAG, "Core-Telecom outgoing onDisconnect: $cause")
                        onDisconnect()
                    },
                    onSetActive = { Log.i(TAG, "Core-Telecom outgoing onSetActive") },
                    onSetInactive = { Log.i(TAG, "Core-Telecom outgoing onSetInactive") },
                ) {
                    activeCallScope = this
                    Log.i(TAG, "Core-Telecom outgoing CallControlScope active: callId=${getCallId()}")
                }
            } catch (e: Exception) {
                Log.w(TAG, "Core-Telecom outgoing addCall warning: ${e.message}")
            }
        }
    }

    fun markActive() {
        scope.launch {
            try {
                val res = activeCallScope?.setActive()
                if (res is CallControlResult.Error) {
                    Log.w(TAG, "Core-Telecom setActive failed: ${res.errorCode}")
                }
            } catch (_: Exception) {}
        }
    }

    fun markDisconnected(local: Boolean) {
        scope.launch {
            try {
                val cause = if (local) DisconnectCause.LOCAL else DisconnectCause.REMOTE
                activeCallScope?.disconnect(DisconnectCause(cause))
            } catch (_: Exception) {}
            activeCallScope = null
        }
    }

    companion object {
        private const val TAG = "CallTelecomManager"
    }
}
