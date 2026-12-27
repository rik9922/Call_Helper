package com.callhelper.wifiphone.lan

import android.content.Context
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import android.net.wifi.WifiManager
import android.os.Build
import android.util.Base64
import android.util.Log
import com.callhelper.wifiphone.net.KeystoreEd25519
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import org.json.JSONObject
import java.net.DatagramPacket
import java.net.InetAddress
import java.net.MulticastSocket
import java.net.NetworkInterface
import java.net.SocketTimeoutException
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledExecutorService
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Gate 6 (DEF-10): Dual-path local LAN peer discovery with zero internet:
 *   1. Android NsdManager mDNS/DNS-SD (`_callhelper._tcp.`)
 *   2. Signed UDP multicast beacons (`239.255.42.99:45454`, proto=callhelper-offline-lan-v3)
 */
class LanDiscoveryManager(
    private val context: Context,
    private val displayName: String,
    private val listenPort: Int,
) {
    private val nsd = context.getSystemService(Context.NSD_SERVICE) as NsdManager
    private val wifiMgr = context.applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager
    private var multicastLock: WifiManager.MulticastLock? = null
    private var mcastSocket: MulticastSocket? = null
    private var scheduler: ScheduledExecutorService? = null
    private val running = AtomicBoolean(false)

    private val selfPeerId by lazy { KeystoreEd25519.peerIdHex16(context) }
    private val selfPubB64 by lazy { KeystoreEd25519.publicKeyBase64(context) }
    private val peersMap = ConcurrentHashMap<String, LanPeer>()
    private val _peers = MutableStateFlow<List<LanPeer>>(emptyList())
    val peers: StateFlow<List<LanPeer>> = _peers.asStateFlow()

    private var regListener: NsdManager.RegistrationListener? = null
    private var discListener: NsdManager.DiscoveryListener? = null

    fun start() {
        if (!running.compareAndSet(false, true)) return
        multicastLock = wifiMgr.createMulticastLock("callhelper:lan_mdns").apply {
            setReferenceCounted(false)
            runCatching { acquire() }
        }
        startNsd()
        startMulticast()
        Log.i(TAG, "LanDiscoveryManager started self=$selfPeerId port=$listenPort ip=${localLanIp()}")
    }

    private fun startNsd() {
        val info = NsdServiceInfo().apply {
            serviceName = "ch-${selfPeerId.take(8)}"
            serviceType = SERVICE_TYPE
            port = listenPort
            setAttribute("peer_id", selfPeerId)
            setAttribute("pubkey", selfPubB64)
            setAttribute("name", displayName)
            setAttribute("scheme", "http")
            setAttribute("ip", localLanIp())
        }
        val rl = object : NsdManager.RegistrationListener {
            override fun onServiceRegistered(s: NsdServiceInfo?) {
                Log.i(TAG, "NSD registered: ${s?.serviceName}")
            }
            override fun onRegistrationFailed(s: NsdServiceInfo?, err: Int) {
                Log.w(TAG, "NSD register failed err=$err")
            }
            override fun onServiceUnregistered(s: NsdServiceInfo?) {}
            override fun onUnregistrationFailed(s: NsdServiceInfo?, err: Int) {}
        }
        regListener = rl
        runCatching { nsd.registerService(info, NsdManager.PROTOCOL_DNS_SD, rl) }

        val dl = object : NsdManager.DiscoveryListener {
            override fun onDiscoveryStarted(regType: String?) {}
            override fun onServiceFound(service: NsdServiceInfo) {
                if (service.serviceType?.contains("_callhelper._tcp") != true) return
                if (service.serviceName == "ch-${selfPeerId.take(8)}") return
                resolveNsdService(service)
            }
            override fun onServiceLost(service: NsdServiceInfo) {}
            override fun onDiscoveryStopped(serviceType: String?) {}
            override fun onStartDiscoveryFailed(serviceType: String?, errorCode: Int) {
                Log.w(TAG, "NSD discovery start failed err=$errorCode")
            }
            override fun onStopDiscoveryFailed(serviceType: String?, errorCode: Int) {}
        }
        discListener = dl
        runCatching { nsd.discoverServices(SERVICE_TYPE, NsdManager.PROTOCOL_DNS_SD, dl) }
    }

    private fun resolveNsdService(service: NsdServiceInfo) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            val exec = Executors.newSingleThreadExecutor()
            runCatching {
                nsd.registerServiceInfoCallback(service, exec, object : NsdManager.ServiceInfoCallback {
                    override fun onServiceInfoCallbackRegistrationFailed(errorCode: Int) {}
                    override fun onServiceUpdated(updated: NsdServiceInfo) {
                        handleResolvedNsd(updated)
                        runCatching { nsd.unregisterServiceInfoCallback(this) }
                    }
                    override fun onServiceLost() {}
                    override fun onServiceInfoCallbackUnregistered() {}
                })
            }
        } else {
            @Suppress("DEPRECATION")
            runCatching {
                nsd.resolveService(service, object : NsdManager.ResolveListener {
                    override fun onResolveFailed(info: NsdServiceInfo?, errorCode: Int) {}
                    override fun onServiceResolved(info: NsdServiceInfo) {
                        handleResolvedNsd(info)
                    }
                })
            }
        }
    }

    private fun handleResolvedNsd(info: NsdServiceInfo) {
        val attrs = info.attributes ?: return
        val peerId = attrs["peer_id"]?.let { String(it, Charsets.UTF_8) }.orEmpty()
        val pubB64 = attrs["pubkey"]?.let { String(it, Charsets.UTF_8) }.orEmpty()
        if (peerId.isBlank() || peerId == selfPeerId || pubB64.isBlank()) return
        if (LanCrypto.peerIdFromPub(pubB64) != peerId) return
        val name = attrs["name"]?.let { String(it, Charsets.UTF_8) }.orEmpty().ifBlank { info.serviceName }
        val scheme = attrs["scheme"]?.let { String(it, Charsets.UTF_8) }.orEmpty().ifBlank { "https" }
        val txtIp = attrs["ip"]?.let { String(it, Charsets.UTF_8) }.orEmpty()
        val resolvedHost = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            info.hostAddresses.firstOrNull { it.address.size == 4 }?.hostAddress.orEmpty()
        } else {
            @Suppress("DEPRECATION")
            info.host?.hostAddress.orEmpty()
        }
        val ip = txtIp.ifBlank { resolvedHost }
        if (ip.isBlank()) return
        recordPeer(
            LanPeer(
                peerId = peerId,
                name = name,
                ip = ip,
                port = info.port,
                scheme = scheme,
                pubkeyB64 = pubB64,
                source = "nsd",
                lastSeenMs = System.currentTimeMillis(),
            )
        )
    }

    private fun startMulticast() {
        val exec = Executors.newScheduledThreadPool(2)
        scheduler = exec
        exec.execute {
            runCatching {
                val sock = MulticastSocket(MCAST_PORT).apply {
                    reuseAddress = true
                    soTimeout = 500
                    joinGroup(InetAddress.getByName(MCAST_GRP))
                }
                mcastSocket = sock
                val buf = ByteArray(4096)
                while (running.get()) {
                    try {
                        val pkt = DatagramPacket(buf, buf.size)
                        sock.receive(pkt)
                        val raw = String(pkt.data, pkt.offset, pkt.length, Charsets.UTF_8)
                        val msg = JSONObject(raw)
                        if (msg.optString("proto") != LanCrypto.BEACON_PROTO) continue
                        val peerId = msg.optString("peer_id")
                        if (peerId.isBlank() || peerId == selfPeerId) continue
                        val pub = msg.optString("pubkey_b64")
                        val sig = msg.optString("signature_b64")
                        val ts = msg.optLong("ts", 0L)
                        val now = System.currentTimeMillis() / 1000L
                        if (kotlin.math.abs(now - ts) > LanCrypto.MAX_CLOCK_SKEW_SEC) continue
                        if (LanCrypto.peerIdFromPub(pub) != peerId) continue
                        val name = msg.optString("name", peerId)
                        val ip = msg.optString("ip", pkt.address?.hostAddress.orEmpty())
                        val port = msg.optInt("port", 8765)
                        val scheme = msg.optString("scheme", "https")
                        val payload = LanCrypto.canonicalBeaconBytes(peerId, name, ip, port, scheme, pub, ts)
                        if (!KeystoreEd25519.verifyEd25519(pub, payload, sig)) continue
                        recordPeer(
                            LanPeer(peerId, name, ip, port, scheme, pub, "multicast", System.currentTimeMillis())
                        )
                    } catch (_: SocketTimeoutException) {
                    } catch (_: Exception) {
                        if (!running.get()) break
                    }
                }
            }.onFailure { err ->
                Log.w(TAG, "Multicast listener error: ${err.message}")
            }
        }

        exec.scheduleAtFixedRate({
            if (!running.get()) return@scheduleAtFixedRate
            runCatching {
                val ts = System.currentTimeMillis() / 1000L
                val ip = localLanIp()
                val payload = LanCrypto.canonicalBeaconBytes(selfPeerId, displayName, ip, listenPort, "http", selfPubB64, ts)
                val sig = KeystoreEd25519.signBytesBase64(context, payload)
                val beacon = JSONObject()
                    .put("proto", LanCrypto.BEACON_PROTO)
                    .put("peer_id", selfPeerId)
                    .put("name", displayName)
                    .put("ip", ip)
                    .put("port", listenPort)
                    .put("scheme", "http")
                    .put("pubkey_b64", selfPubB64)
                    .put("ts", ts)
                    .put("signature_b64", sig)
                    .toString()
                    .toByteArray(Charsets.UTF_8)
                val pkt = DatagramPacket(beacon, beacon.size, InetAddress.getByName(MCAST_GRP), MCAST_PORT)
                mcastSocket?.send(pkt)
            }
        }, 0L, 1000L, TimeUnit.MILLISECONDS)
    }

    private fun recordPeer(peer: LanPeer) {
        val isNew = !peersMap.containsKey(peer.peerId)
        peersMap[peer.peerId] = peer
        val now = System.currentTimeMillis()
        peersMap.entries.removeIf { now - it.value.lastSeenMs > 10_000L }
        _peers.value = peersMap.values.sortedBy { it.name }
        if (isNew) {
            Log.i(TAG, "LAN_PEER_DISCOVERED peerId=${peer.peerId} name=${peer.name} ip=${peer.ip} port=${peer.port} source=${peer.source}")
        }
    }

    fun stop() {
        if (!running.compareAndSet(true, false)) return
        regListener?.let { runCatching { nsd.unregisterService(it) } }
        discListener?.let { runCatching { nsd.stopServiceDiscovery(it) } }
        regListener = null
        discListener = null
        runCatching { mcastSocket?.close() }
        mcastSocket = null
        scheduler?.shutdownNow()
        scheduler = null
        runCatching { if (multicastLock?.isHeld == true) multicastLock?.release() }
        multicastLock = null
        peersMap.clear()
        _peers.value = emptyList()
    }

    companion object {
        private const val TAG = "LanDiscovery"
        const val SERVICE_TYPE = "_callhelper._tcp."
        const val MCAST_GRP = "239.255.42.99"
        const val MCAST_PORT = 45454

        fun localLanIp(): String {
            return runCatching {
                val ifaces = NetworkInterface.getNetworkInterfaces()
                while (ifaces.hasMoreElements()) {
                    val ni = ifaces.nextElement()
                    if (!ni.isUp || ni.isLoopback) continue
                    if (ni.name.startsWith("wlan") || ni.name.startsWith("en")) {
                        val addrs = ni.inetAddresses
                        while (addrs.hasMoreElements()) {
                            val a = addrs.nextElement()
                            if (!a.isLoopbackAddress && a.address.size == 4) return a.hostAddress.orEmpty()
                        }
                    }
                }
                "127.0.0.1"
            }.getOrDefault("127.0.0.1")
        }
    }
}
