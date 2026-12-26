package com.callhelper.wifiphone

import android.app.Application
import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.Context
import android.os.Build
import android.util.Log
import androidx.core.telecom.CallsManager
import com.callhelper.wifiphone.webrtc.WebRtcAudioEngine

class CallHelperApp : Application() {

    lateinit var callsManager: CallsManager
        private set

    override fun onCreate() {
        super.onCreate()
        instance = this
        createNotificationChannels()
        WebRtcAudioEngine.initGlobal(this)
        callsManager = CallsManager(this)
        try {
            callsManager.registerAppWithTelecom(CallsManager.CAPABILITY_BASELINE)
            Log.i(TAG, "Registered com.callhelper.wifiphone with Jetpack Core-Telecom")
        } catch (e: Exception) {
            Log.w(TAG, "Core-Telecom registration warning: ${e.message}")
        }
    }

    private fun createNotificationChannels() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager

            val fgChannel = NotificationChannel(
                CHANNEL_SERVICE,
                "Wi-Fi Calling Connection",
                NotificationManager.IMPORTANCE_LOW
            ).apply {
                description = "Keeps SIM-less Wi-Fi calling signaling connected"
                setShowBadge(false)
            }

            val callChannel = NotificationChannel(
                CHANNEL_INCOMING,
                "Incoming Calls",
                NotificationManager.IMPORTANCE_HIGH
            ).apply {
                description = "Full-screen lock-screen incoming VoIP calls"
                lockscreenVisibility = android.app.Notification.VISIBILITY_PUBLIC
                enableVibration(true)
            }

            nm.createNotificationChannel(fgChannel)
            nm.createNotificationChannel(callChannel)
        }
    }

    companion object {
        private const val TAG = "CallHelperApp"
        const val CHANNEL_SERVICE = "callhelper_service"
        const val CHANNEL_INCOMING = "callhelper_incoming_calls"
        lateinit var instance: CallHelperApp
            private set
    }
}
