package com.callhelper.wifiphone.net

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.util.Log
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledFuture
import java.util.concurrent.TimeUnit

/**
 * Gate 5 (DEF-07): Monitors default Android network transitions via
 * ConnectivityManager.registerDefaultNetworkCallback() and triggers debounced
 * reconnection + ICE restart callbacks when connectivity drops/recovers or switches
 * transport (e.g. Wi-Fi -> Cellular / Wi-Fi A -> Wi-Fi B).
 */
class NetworkMonitorHelper(
    context: Context,
    private val listener: Listener,
) {
    interface Listener {
        fun onNetworkLost()
        fun onNetworkRestored(transportLabel: String, switched: Boolean)
    }

    private val cm = context.applicationContext.getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
    private val executor = Executors.newSingleThreadScheduledExecutor()

    @Volatile
    private var registered = false
    @Volatile
    private var seenInitial = false
    @Volatile
    private var hadLost = false
    @Volatile
    private var currentHandle: Long? = null
    @Volatile
    private var pendingRestore: ScheduledFuture<*>? = null

    private val callback = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(network: Network) {
            val handle = network.networkHandle
            val transport = transportName(cm.getNetworkCapabilities(network))
            if (!seenInitial) {
                seenInitial = true
                currentHandle = handle
                Log.i(TAG, "NET_INITIAL handle=$handle transport=$transport")
                return
            }
            val switched = hadLost || (currentHandle != null && currentHandle != handle)
            currentHandle = handle
            hadLost = false
            if (switched) {
                scheduleRestored(transport, switched = true)
            }
        }

        override fun onCapabilitiesChanged(network: Network, caps: NetworkCapabilities) {
            if (!seenInitial) return
            val handle = network.networkHandle
            val switched = currentHandle != null && currentHandle != handle
            if (switched) {
                currentHandle = handle
                hadLost = false
                scheduleRestored(transportName(caps), switched = true)
            }
        }

        override fun onLost(network: Network) {
            if (!seenInitial) return
            val handle = network.networkHandle
            if (currentHandle == null || currentHandle == handle) {
                hadLost = true
                pendingRestore?.cancel(false)
                Log.i(TAG, "NET_LOST handle=$handle")
                listener.onNetworkLost()
            }
        }
    }

    private fun scheduleRestored(transport: String, switched: Boolean) {
        pendingRestore?.cancel(false)
        pendingRestore = executor.schedule({
            Log.i(TAG, "NET_RESTORED transport=$transport switched=$switched")
            listener.onNetworkRestored(transport, switched)
        }, 400L, TimeUnit.MILLISECONDS)
    }

    private fun transportName(caps: NetworkCapabilities?): String {
        if (caps == null) return "UNKNOWN"
        return when {
            caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) -> "WIFI"
            caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) -> "CELLULAR"
            caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN) -> "VPN"
            caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET) -> "ETHERNET"
            else -> "OTHER"
        }
    }

    fun start() {
        if (registered) return
        try {
            cm.registerDefaultNetworkCallback(callback)
            registered = true
            Log.i(TAG, "NetworkMonitorHelper started")
        } catch (e: Exception) {
            Log.w(TAG, "Failed to register network callback: ${e.message}")
        }
    }

    fun stop() {
        pendingRestore?.cancel(false)
        if (registered) {
            runCatching { cm.unregisterNetworkCallback(callback) }
            registered = false
        }
        executor.shutdownNow()
    }

    companion object {
        private const val TAG = "NetworkMonitor"
    }
}
