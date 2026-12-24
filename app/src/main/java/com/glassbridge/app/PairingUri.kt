package com.glassbridge.app

import android.net.Uri

data class PairingRequest(
    val hostId: String,
    val name: String,
    val platform: String,
    val ips: List<String>,
    val port: Int,
    val code: String,
    val profile: String = "studio"
)

object PairingUri {
    private val IPV4_RE = Regex("^\\d{1,3}(\\.\\d{1,3}){3}\$")

    fun parse(uri: Uri?): PairingRequest? {
        if (uri == null) return null
        if (!"glassbridge".equals(uri.scheme, ignoreCase = true)) return null
        if (!"pair".equals(uri.host, ignoreCase = true)) return null
        val code = uri.getQueryParameter("code")?.trim().orEmpty()
        if (code.length < 4 || code.length > 24) return null
        val port = uri.getQueryParameter("port")?.toIntOrNull() ?: 8765
        if (port !in 1..65535) return null
        val primary = uri.getQueryParameter("ip")?.trim().orEmpty()
        val extras = uri.getQueryParameter("ips")?.split(",")?.map { it.trim() }.orEmpty()
        val ips = (listOf(primary) + extras).filter { RouteSelector.validIp(it) }.distinct().take(6)
        if (ips.isEmpty()) return null
        return PairingRequest(
            hostId = uri.getQueryParameter("id")?.trim().orEmpty().ifBlank { ips.first() },
            name = uri.getQueryParameter("name")?.trim().orEmpty().ifBlank { ips.first() }.take(40),
            platform = uri.getQueryParameter("os")?.trim().orEmpty().ifBlank { "computer" }.take(20),
            ips = ips,
            port = port,
            code = code,
            profile = uri.getQueryParameter("profile")?.takeIf { it in listOf("personal","studio","guest") } ?: "studio"
        )
    }
}
