package com.glassbridge.app

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import java.util.concurrent.ConcurrentHashMap

/** Only private LAN and Tailscale CGNAT addresses; never send credentials to public IPs. */
object RouteSelector {
    data class Route(val ip: String, val latency: Long, val internet: Boolean)
    private val currentRoutes = ConcurrentHashMap<String, String>()

    fun validIp(raw: String): Boolean {
        val parts = raw.trim().split(".").map { it.toIntOrNull() ?: return false }
        if (parts.size != 4 || parts.any { it !in 0..255 }) return false
        return parts[0] == 10 ||
            (parts[0] == 172 && parts[1] in 16..31) ||
            (parts[0] == 192 && parts[1] == 168) ||
            (parts[0] == 100 && parts[1] in 64..127)
    }
    fun internet(ip: String) = ip.split(".").let { it.size==4 && it[0]=="100" && (it[1].toIntOrNull() ?: 0) in 64..127 }
    fun route(host: SavedHost): String = currentRoutes[host.id]?.takeIf(::validIp) ?: host.ip
    fun baseUrl(host: SavedHost) = "http://${route(host)}:${host.port}"
    fun set(host: SavedHost, ip: String) { if(validIp(ip)) currentRoutes[host.id]=ip }
    fun clear(host: SavedHost) { currentRoutes.remove(host.id) }

    suspend fun choose(ips: List<String>, port: Int, expectedId: String, timeoutMs: Int = 1600): Route? = coroutineScope {
        if(port !in 1..65535) return@coroutineScope null
        // Concurrent probes are bounded; local path wins if available.
        ips.filter(::validIp).distinct().take(6).map { ip ->
            async(Dispatchers.IO) {
                val (ok, latency, json)=BridgeApi.probeHealth(ip,port,timeoutMs)
                if(ok && json?.optString("type")=="glassbridge_host" &&
                    (expectedId.isBlank() || json.optString("id")==expectedId))
                    Route(ip,latency,internet(ip)) else null
            }
        }.awaitAll().filterNotNull().sortedWith(compareBy<Route> { it.internet }.thenBy { it.latency }).firstOrNull()
    }

    suspend fun reconnect(host: SavedHost): Route? {
        val current=route(host)
        // Fast path for a healthy saved local route. No full scan on every share.
        if(!internet(current)){
            val (ok,ms,j)=kotlinx.coroutines.withContext(Dispatchers.IO){BridgeApi.probeHealth(current,host.port,650)}
            if(ok && j?.optString("id")==host.id)return Route(current,ms,false)
        }
        val chosen=choose(listOf(current,host.ip)+host.alternateIps,host.port,host.id)
        if(chosen!=null)set(host,chosen.ip)
        return chosen
    }
}
