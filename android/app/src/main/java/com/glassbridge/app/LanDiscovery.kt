package com.glassbridge.app

import android.content.Context
import android.net.wifi.WifiManager
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.Inet4Address
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.NetworkInterface
import java.net.SocketTimeoutException
import java.util.concurrent.ConcurrentHashMap

object LanDiscovery {
    private const val UDP_PORT = 8766
    private const val HTTP_PORT = 8765

    private data class IfaceInfo(val name: String, val ip: String, val broadcast: InetAddress?, val prefix: String)

    private fun localInterfaces(): List<IfaceInfo> {
        val list = mutableListOf<IfaceInfo>()
        try {
            val ifaces = NetworkInterface.getNetworkInterfaces() ?: return list
            while (ifaces.hasMoreElements()) {
                val nif = ifaces.nextElement()
                if (!nif.isUp || nif.isLoopback || nif.isVirtual) continue
                val low = nif.name.lowercase()
                if (!listOf("wlan","swlan","ap","softap","eth","wifi").any { low.startsWith(it) }) continue
                for (ia in nif.interfaceAddresses) {
                    val addr = ia.address
                    if (addr is Inet4Address && !addr.isLoopbackAddress && !addr.isLinkLocalAddress) {
                        val ip = addr.hostAddress ?: continue
                        val parts = ip.split(".")
                        if (parts.size == 4 && RouteSelector.validIp(ip) && !RouteSelector.internet(ip)) {
                            list.add(IfaceInfo(nif.name, ip, ia.broadcast, "${parts[0]}.${parts[1]}.${parts[2]}"))
                        }
                    }
                }
            }
        } catch (_: Exception) {}
        return list
    }

    private fun arpNeighborIps(): List<String> {
        val ips = mutableListOf<String>()
        try {
            val f = File("/proc/net/arp")
            if (f.canRead()) {
                f.readLines().drop(1).forEach { line ->
                    val cols = line.trim().split(Regex("""\s+"""))
                    if (cols.size >= 4 && cols[2] != "0x0") ips.add(cols[0])
                }
            }
        } catch (_: Exception) {}
        return ips
    }

    private fun registerFromJson(ctx: Context, found: ConcurrentHashMap<String, DiscoveredHost>, o: JSONObject, fallbackIp: String, via: String) {
        if (o.optString("type") != "glassbridge_host") return
        val id = o.optString("id", fallbackIp)
        val ip = fallbackIp.ifBlank { o.optString("ip") }
        val port = o.optInt("port", HTTP_PORT)
        if (!RouteSelector.validIp(ip) || port !in 1..65535) return
        val ips = mutableListOf(ip)
        val arr = o.optJSONArray("ips")
        if (arr != null) for (i in 0 until arr.length()) {
            val v = arr.optString(i)
            if (RouteSelector.validIp(v) && !ips.contains(v)) ips.add(v)
        }
        val host = DiscoveredHost(
            id = id,
            name = o.optString("name", ip),
            platform = o.optString("platform", "windows"),
            ip = ip,
            port = port,
            ips = ips,
            via = via,
            state = o.optString("state", "SEARCHING")
        )
        found[id] = host
        // A beacon is only a discovery hint. Never rewrite saved credentials from UDP alone.
    }

    suspend fun scan(ctx: Context, includeSubnetSweep: Boolean = true): List<DiscoveredHost> = withContext(Dispatchers.IO) {
        val found = ConcurrentHashMap<String, DiscoveredHost>()
        val ifaces = localInterfaces()
        val wm = ctx.applicationContext.getSystemService(Context.WIFI_SERVICE) as? WifiManager
        val mlock = try {
            wm?.createMulticastLock("GlassBridgeDiscovery")?.apply {
                setReferenceCounted(false)
                acquire()
            }
        } catch (_: Exception) {
            null
        }

        try {
            coroutineScope {
                // Layer 1 + 2: Bind UDP 8766 to receive passive unicast/hotspot beacons AND send per-interface directed broadcasts
                val udpJob = async(Dispatchers.IO) {
                    var sock: DatagramSocket? = null
                    try {
                        sock = DatagramSocket(null).apply {
                            reuseAddress = true
                            broadcast = true
                            soTimeout = 300
                            bind(InetSocketAddress(UDP_PORT))
                        }
                    } catch (_: Exception) {
                        sock = try {
                            DatagramSocket().apply {
                                broadcast = true
                                soTimeout = 300
                            }
                        } catch (_: Exception) {
                            null
                        }
                    }
                    val activeSocket = sock
                    if (activeSocket != null) {
                        try {
                            val probe = "GLASSBRIDGE_DISCOVER_V3".toByteArray(Charsets.UTF_8)
                            fun sendProbes() {
                                val targets = LinkedHashSet<InetAddress>()
                                ifaces.forEach { it.broadcast?.let(targets::add) }
                                if (ifaces.isNotEmpty()) try { targets.add(InetAddress.getByName("255.255.255.255")) } catch (_: Exception) {}
                                targets.forEach { dst ->
                                    try { activeSocket.send(DatagramPacket(probe, probe.size, dst, UDP_PORT)) } catch (_: Exception) {}
                                }
                            }
                            sendProbes()
                            val buf = ByteArray(1536)
                            val deadline = System.currentTimeMillis() + 1100L
                            var lastSend = System.currentTimeMillis()
                            while (System.currentTimeMillis() < deadline) {
                                try {
                                    val pkt = DatagramPacket(buf, buf.size)
                                    activeSocket.receive(pkt)
                                    val raw = String(pkt.data, 0, pkt.length, Charsets.UTF_8)
                                    val srcIp = pkt.address?.hostAddress ?: ""
                                    registerFromJson(ctx, found, JSONObject(raw), srcIp, "UDP")
                                } catch (_: SocketTimeoutException) {
                                    if (System.currentTimeMillis() - lastSend > 550L) {
                                        lastSend = System.currentTimeMillis()
                                        sendProbes()
                                    }
                                } catch (_: Exception) {}
                            }
                        } finally {
                            activeSocket.close()
                        }
                    }
                }

                // Fast Layer: Probe saved hosts + ARP neighbors immediately via TCP /api/health
                val priorityIps = LinkedHashSet<Pair<String, Int>>()
                HostStore.listHosts(ctx).forEach { h ->
                    priorityIps.add(h.ip to h.port)
                    h.alternateIps.forEach { priorityIps.add(it to h.port) }
                }
                arpNeighborIps().filter { RouteSelector.validIp(it) && !RouteSelector.internet(it) }.take(24).forEach { priorityIps.add(it to HTTP_PORT) }
                val priJob = async(Dispatchers.IO) {
                    val sem = Semaphore(20)
                    priorityIps.take(36).map { (ip, port) ->
                        async {
                            sem.withPermit {
                                val (ok, _, obj) = BridgeApi.probeHealth(ip, port, timeoutMs = 1200)
                                if (ok && obj != null) registerFromJson(ctx, found, obj, ip, "Direct")
                            }
                        }
                    }.awaitAll()
                }

                priJob.await()
                udpJob.await()

                // Layer 3: If UDP broadcast dropped (common on Android Personal Hotspot), bounded TCP /24 sweep
                if (includeSubnetSweep && found.isEmpty()) {
                    val myIps = ifaces.map { it.ip }.toSet()
                    val prefixes = ifaces.map { it.prefix }.distinct().take(1)
                    val sem = Semaphore(32)
                    prefixes.flatMap { pfx ->
                        (1..254).mapNotNull { host ->
                            val ip = "$pfx.$host"
                            if (ip in myIps) null else async {
                                sem.withPermit {
                                    val (ok, _, obj) = BridgeApi.probeHealth(ip, HTTP_PORT, timeoutMs = 240)
                                    if (ok && obj != null) registerFromJson(ctx, found, obj, ip, "Hotspot Sweep")
                                }
                            }
                        }
                    }.awaitAll()
                }
            }
        } finally {
            try { mlock?.let { if (it.isHeld) it.release() } } catch (_: Exception) {}
        }
        found.values.toList().sortedBy { it.name.lowercase() }
    }
}
