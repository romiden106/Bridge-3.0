package com.glassbridge.app

import android.content.ContentValues
import android.content.Context
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import android.provider.OpenableColumns
import android.webkit.MimeTypeMap
import org.json.JSONObject
import java.io.BufferedInputStream
import java.io.OutputStream
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder

object BridgeApi {
    fun probeHealth(ip: String, port: Int, timeoutMs: Int = 900): Triple<Boolean, Long, JSONObject?> {
        if (!RouteSelector.validIp(ip) || port !in 1..65535) return Triple(false, -1L, null)
        val t0 = System.currentTimeMillis()
        var conn: HttpURLConnection? = null
        return try {
            conn = (URL("http://$ip:$port/api/health").openConnection() as HttpURLConnection).apply {
                instanceFollowRedirects = false
                requestMethod = "GET"
                connectTimeout = timeoutMs
                readTimeout = timeoutMs
            }
            if (conn.responseCode == 200) {
                val txt = conn.inputStream.bufferedReader().readText()
                Triple(true, System.currentTimeMillis() - t0, JSONObject(txt))
            } else {
                Triple(false, -1L, null)
            }
        } catch (_: Exception) {
            Triple(false, -1L, null)
        } finally {
            conn?.disconnect()
        }
    }

    fun exchangePairCode(ctx: Context, ip: String, port: Int, code: String, expectedId: String = ""): Pair<Boolean, JSONObject> {
        if (!RouteSelector.validIp(ip) || port !in 1..65535) return Pair(false, JSONObject().put("error", "Use a private LAN or Tailscale IPv4 address"))
        var conn: HttpURLConnection? = null
        return try {
            conn = (URL("http://$ip:$port/api/pair/exchange").openConnection() as HttpURLConnection).apply {
                instanceFollowRedirects = false
                requestMethod = "POST"
                connectTimeout = 5500
                readTimeout = 10000
                doOutput = true
                setRequestProperty("Content-Type", "application/json")
            }
            val body = JSONObject()
                .put("code", code)
                .put("host_id", expectedId)
                .put("device_id", HostStore.getClientDeviceId(ctx))
                .put("device_name", Build.MODEL ?: "Android")
                .put("platform", "android")
                .toString()
                .toByteArray(Charsets.UTF_8)
            conn.outputStream.use { it.write(body) }
            val rc = conn.responseCode
            val stream = if (rc in 200..299) conn.inputStream else conn.errorStream
            Pair(rc == 200, JSONObject(stream?.bufferedReader()?.readText() ?: "{}"))
        } catch (e: Exception) {
            Pair(false, JSONObject().put("error", e.message ?: "Connection failed"))
        } finally {
            conn?.disconnect()
        }
    }

    fun postJson(host: SavedHost, path: String, payload: JSONObject): JSONObject? {
        if (!RouteSelector.validIp(RouteSelector.route(host)) || !path.startsWith("/api/")) return null
        var conn: HttpURLConnection? = null
        return try {
            conn = (URL("${host.baseUrl}$path").openConnection() as HttpURLConnection).apply {
                instanceFollowRedirects = false
                requestMethod = "POST"
                connectTimeout = if (path == "/api/touchpad") 650 else 4000
                readTimeout = if (path == "/api/touchpad") 750 else 10000
                doOutput = true
                setRequestProperty("Content-Type", "application/json")
                setRequestProperty("Authorization", "Bearer ${host.token}")
            }
            conn.outputStream.use { it.write(payload.toString().toByteArray(Charsets.UTF_8)) }
            val rc = conn.responseCode
            val stream = if (rc in 200..299) conn.inputStream else conn.errorStream
            JSONObject(stream?.bufferedReader()?.readText() ?: "{}").put("_http", rc)
        } catch (_: Exception) {
            null
        } finally {
            conn?.disconnect()
        }
    }

    fun getJson(host: SavedHost, path: String): JSONObject? {
        if (!RouteSelector.validIp(RouteSelector.route(host)) || !path.startsWith("/api/")) return null
        var conn: HttpURLConnection? = null
        return try {
            conn = (URL("${host.baseUrl}$path").openConnection() as HttpURLConnection).apply {
                instanceFollowRedirects = false
                requestMethod = "GET"
                connectTimeout = 4000
                readTimeout = 6000
                setRequestProperty("Authorization", "Bearer ${host.token}")
            }
            val rc = conn.responseCode
            if (rc !in 200..299) return null
            JSONObject(conn.inputStream.bufferedReader().readText())
        } catch (_: Exception) {
            null
        } finally {
            conn?.disconnect()
        }
    }

    fun pushClipboard(ctx: Context, host: SavedHost, text: String, sensitive: Boolean, auto: Boolean, force: Boolean = false): Pair<Boolean, String> {
        if (!force && ClipboardGuard.isDuplicate(text)) return Pair(true, "dup")
        val prefs = HostStore.getPrefs(ctx)
        if (sensitive && prefs.blockSensitiveSync) return Pair(false, "blocked_sensitive")
        val eid = java.util.UUID.randomUUID().toString().replace("-", "").take(16)
        val payload = JSONObject()
            .put("text", text)
            .put("origin_id", HostStore.getClientDeviceId(ctx))
            .put("event_id", eid)
            .put("sensitive", sensitive)
            .put("auto", auto)
            .put("force", force)
        val res = postJson(host, "/api/clipboard", payload) ?: return Pair(false, "unreachable")
        return when {
            res.optBoolean("blocked_sensitive") -> Pair(false, "Sensitive clipboard blocked")
            res.optBoolean("ok") -> { ClipboardGuard.record(text, eid); Pair(true, if (res.optBoolean("opened_on_pc")) "opened" else "sent") }
            res.optInt("_http") == 423 -> Pair(false, "paused")
            res.optInt("_http") == 403 -> Pair(false, "denied")
            else -> Pair(false, res.optString("error", "failed"))
        }
    }

    fun resolveMeta(ctx: Context, uri: Uri): Pair<String, Long> {
        var name = "file_${System.currentTimeMillis()}"
        var size = -1L
        ctx.contentResolver.query(uri, null, null, null, null)?.use { c ->
            val ni = c.getColumnIndex(OpenableColumns.DISPLAY_NAME)
            val si = c.getColumnIndex(OpenableColumns.SIZE)
            if (c.moveToFirst()) {
                if (ni >= 0) name = c.getString(ni) ?: name
                if (si >= 0) size = c.getLong(si)
            }
        }
        return Pair(name, size)
    }

    fun uploadUri(ctx: Context, host: SavedHost, uri: Uri, onProgress: (Int) -> Unit): Pair<Boolean, String> {
        var conn: HttpURLConnection? = null
        return try {
            if (!RouteSelector.validIp(RouteSelector.route(host))) return Pair(false,"Invalid saved address")
            val (name, size) = resolveMeta(ctx,uri)
            val encoded=URLEncoder.encode(name,"UTF-8").replace("+","%20")
            val c=(URL("${host.baseUrl}/api/upload").openConnection() as HttpURLConnection).apply {
                instanceFollowRedirects=false
                requestMethod="POST"; connectTimeout=6500; readTimeout=180000; doOutput=true
                setRequestProperty("Authorization","Bearer ${host.token}")
                setRequestProperty("X-Direction","from_phone");setRequestProperty("X-Filename",encoded)
                if(size>=0)setFixedLengthStreamingMode(size) else setChunkedStreamingMode(512*1024)
            }
            conn=c
            var sent=0L;var lastPct=-1
            val input=ctx.contentResolver.openInputStream(uri) ?: return Pair(false,"Cannot read this file")
            input.use { src ->
                c.outputStream.use { out ->
                    val buf=ByteArray(512*1024)
                    while(true){
                        val n=src.read(buf);if(n<0)break;if(n==0)continue
                        out.write(buf,0,n);sent+=n
                        if(size>0){val pct=((sent*100)/size).toInt().coerceIn(0,100); if(pct!=lastPct){lastPct=pct;onProgress(pct)}}
                    }
                }
            }
            val rc=c.responseCode
            val stream=if(rc in 200..299)c.inputStream else c.errorStream
            val result=JSONObject(stream?.bufferedReader()?.use { it.readText() } ?: "{}")
            if(rc in 200..299 && result.optBoolean("ok")) Pair(true,result.optString("filename",name))
            else Pair(false,result.optString("error","Transfer failed (HTTP $rc)"))
        } catch(e:Exception){ Pair(false,e.message?.take(100) ?: "Transfer stopped. Retry from Share.") }
        finally { conn?.disconnect() }
    }

    fun downloadToDownloads(ctx: Context, host: SavedHost, relUrl: String, filename: String, onProgress: (Int) -> Unit): Uri? {
        if(!relUrl.startsWith("/api/download/to_phone/") || relUrl.contains("://") || !RouteSelector.validIp(RouteSelector.route(host))) return null
        var conn: HttpURLConnection?=null
        var item: Uri?=null
        var saved=false
        val resolver=ctx.contentResolver
        return try {
            val clean=filename.substringAfterLast('/').substringAfterLast('\\').take(180).ifBlank{"GlassBridge_file"}
            val ext=clean.substringAfterLast('.',"").lowercase()
            val mime=MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext) ?: "application/octet-stream"
            val values=ContentValues().apply {
                put(MediaStore.Downloads.DISPLAY_NAME,clean);put(MediaStore.Downloads.MIME_TYPE,mime)
                put(MediaStore.Downloads.RELATIVE_PATH,"${Environment.DIRECTORY_DOWNLOADS}/GlassBridge")
                put(MediaStore.Downloads.IS_PENDING,1)
            }
            val c=(URL("${host.baseUrl}$relUrl").openConnection() as HttpURLConnection).apply {
                instanceFollowRedirects=false;requestMethod="GET";connectTimeout=6500;readTimeout=180000
                setRequestProperty("Authorization","Bearer ${host.token}")
            }
            conn=c
            if(c.responseCode !in 200..299)return null
            val uri=resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI,values) ?: return null
            item=uri
            val total=c.contentLengthLong
            var received=0L;var lastPct=-1
            val out=resolver.openOutputStream(uri) ?: return null
            out.use { dest -> BufferedInputStream(c.inputStream,512*1024).use { input ->
                val buf=ByteArray(512*1024)
                while(true){val n=input.read(buf);if(n<0)break;if(n==0)continue
                    dest.write(buf,0,n);received+=n
                    if(total>0){ val pct=((received*100)/total).toInt().coerceIn(0,100);if(pct!=lastPct){lastPct=pct;onProgress(pct)} }
                }
            } }
            if(total>=0 && received!=total)return null
            values.clear();values.put(MediaStore.Downloads.IS_PENDING,0)
            resolver.update(uri,values,null,null);saved=true;uri
        } catch(_:Exception){null}
        finally { conn?.disconnect(); if(!saved) item?.let { try { resolver.delete(it,null,null) } catch(_:Exception){} } }
    }
}
