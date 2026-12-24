package com.glassbridge.app

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject
import java.util.UUID

data class SavedHost(
    val id: String,
    val name: String,
    val platform: String,
    val ip: String,
    val port: Int,
    val token: String,
    val alternateIps: List<String> = emptyList()
) {
    val baseUrl: String get() = RouteSelector.baseUrl(this)
}

data class DiscoveredHost(
    val id: String,
    val name: String,
    val platform: String,
    val ip: String,
    val port: Int,
    val ips: List<String> = listOf(ip),
    val via: String = "UDP",
    val state: String = "SEARCHING"
)

data class AppPrefs(
    val autoSaveFiles: Boolean = true,
    val autoCopyClip: Boolean = true,
    val syncOnOpen: Boolean = true,
    val blockSensitiveSync: Boolean = true,
    val notifyFiles: Boolean = true,
    val notifyClips: Boolean = true,
    val bgListener: Boolean = true,
    val lowPower: Boolean = false,
    val autoReconnect: Boolean = true,
    val mirrorNotifications: Boolean = false,
    val notificationPreviews: Boolean = false,
    val blockedNotificationApps: String = ""
)

object HostStore {
    private const val PREF = "glassbridge_store"
    private fun sp(ctx: Context) = ctx.getSharedPreferences(PREF, Context.MODE_PRIVATE)

    fun getClientDeviceId(ctx: Context): String {
        val existing = sp(ctx).getString("client_device_id", null)
        if (!existing.isNullOrBlank()) return existing
        val created = "and_" + UUID.randomUUID().toString().replace("-", "").take(12)
        sp(ctx).edit().putString("client_device_id", created).apply()
        return created
    }

    fun listHosts(ctx: Context): List<SavedHost> {
        val raw = sp(ctx).getString("hosts", "[]") ?: "[]"
        val arr = try { JSONArray(raw) } catch (_: Exception) { JSONArray() }
        val out = mutableListOf<SavedHost>()
        for (i in 0 until arr.length()) {
            val o = arr.getJSONObject(i)
            val alts = mutableListOf<String>()
            val aa = o.optJSONArray("alts")
            if (aa != null) for (j in 0 until aa.length()) alts.add(aa.optString(j))
            out.add(
                SavedHost(
                    id = o.optString("id"),
                    name = o.optString("name", "Computer"),
                    platform = o.optString("platform", "windows"),
                    ip = o.optString("ip"),
                    port = o.optInt("port", 8765),
                    token = o.optString("token"),
                    alternateIps = alts.filter { it.isNotBlank() }
                )
            )
        }
        return out
    }

    private fun saveList(ctx: Context, list: List<SavedHost>, activeId: String? = null) {
        val arr = JSONArray()
        list.forEach {
            arr.put(JSONObject().apply {
                put("id", it.id); put("name", it.name); put("platform", it.platform)
                put("ip", it.ip); put("port", it.port); put("token", it.token)
                put("alts", JSONArray(it.alternateIps.filter(RouteSelector::validIp).distinct().take(6)))
            })
        }
        val ed = sp(ctx).edit().putString("hosts", arr.toString())
        if (activeId != null) ed.putString("active_id", activeId)
        ed.apply()
    }

    fun upsertHost(ctx: Context, host: SavedHost, makeActive: Boolean = true) {
        val list = listHosts(ctx).filterNot { it.id == host.id || (it.ip == host.ip && it.port == host.port) }.toMutableList()
        list.add(0, host)
        saveList(ctx, list, if (makeActive) host.id else null)
    }

    fun updateHostIpIfKnown(ctx: Context, id: String, newIp: String, newPort: Int, alts: List<String> = emptyList()) {
        val existing = listHosts(ctx).firstOrNull { it.id == id } ?: return
        val mergedAlts = (listOf(newIp) + alts + existing.alternateIps).filter(RouteSelector::validIp).distinct().take(6)
        if (existing.ip != newIp || existing.port != newPort || mergedAlts != existing.alternateIps) {
            upsertHost(ctx, existing.copy(ip = newIp, port = newPort, alternateIps = mergedAlts), makeActive = getActiveHost(ctx)?.id == id)
        }
    }

    fun removeHost(ctx: Context, id: String) {
        saveList(ctx, listHosts(ctx).filterNot { it.id == id })
    }

    fun setActiveHost(ctx: Context, id: String) {
        sp(ctx).edit().putString("active_id", id).apply()
    }

    fun getActiveHost(ctx: Context): SavedHost? {
        val list = listHosts(ctx)
        val aid = sp(ctx).getString("active_id", null)
        return list.firstOrNull { it.id == aid } ?: list.firstOrNull()
    }

    fun getPrefs(ctx: Context): AppPrefs {
        val p = sp(ctx)
        return AppPrefs(
            autoSaveFiles = p.getBoolean("autoSaveFiles", true),
            autoCopyClip = p.getBoolean("autoCopyClip", true),
            syncOnOpen = p.getBoolean("syncOnOpen", true),
            blockSensitiveSync = p.getBoolean("blockSensitiveSync", true),
            notifyFiles = p.getBoolean("notifyFiles", true),
            notifyClips = p.getBoolean("notifyClips", true),
            bgListener = p.getBoolean("bgListener", true),
            lowPower = p.getBoolean("lowPower", false),
            autoReconnect = p.getBoolean("autoReconnect", true),
            mirrorNotifications = p.getBoolean("mirrorNotifications", false),
            notificationPreviews = p.getBoolean("notificationPreviews", false),
            blockedNotificationApps = p.getString("blockedNotificationApps", "") ?: ""
        )
    }

    fun savePrefs(ctx: Context, prefs: AppPrefs) {
        sp(ctx).edit()
            .putBoolean("autoSaveFiles", prefs.autoSaveFiles)
            .putBoolean("autoCopyClip", prefs.autoCopyClip)
            .putBoolean("syncOnOpen", prefs.syncOnOpen)
            .putBoolean("blockSensitiveSync", prefs.blockSensitiveSync)
            .putBoolean("notifyFiles", prefs.notifyFiles)
            .putBoolean("notifyClips", prefs.notifyClips)
            .putBoolean("bgListener", prefs.bgListener)
            .putBoolean("lowPower", prefs.lowPower)
            .putBoolean("autoReconnect", prefs.autoReconnect)
            .putBoolean("mirrorNotifications", prefs.mirrorNotifications)
            .putBoolean("notificationPreviews", prefs.notificationPreviews)
            .putString("blockedNotificationApps", prefs.blockedNotificationApps)
            .apply()
    }
}
