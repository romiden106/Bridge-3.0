package com.glassbridge.app

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.ClipData
import android.content.ClipboardManager
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.media.AudioManager
import android.media.RingtoneManager
import android.os.BatteryManager
import android.hardware.camera2.CameraManager
import android.content.pm.PackageManager
import androidx.core.content.ContextCompat

import android.os.Build
import android.os.IBinder
import android.service.quicksettings.TileService
import androidx.core.app.NotificationCompat
import kotlinx.coroutines.*
import kotlinx.coroutines.channels.Channel
import java.util.concurrent.ConcurrentHashMap
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import org.json.JSONObject
import java.io.BufferedReader
import java.io.InputStreamReader
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import java.util.concurrent.atomic.AtomicInteger

enum class ConnectionState { CONNECTED, SEARCHING, PAUSED, SLEEPING, DISCONNECTED, ERROR }

data class ServiceStatus(
    val state: ConnectionState = ConnectionState.DISCONNECTED,
    val hostName: String = "",
    val pausedUntilMs: Long = 0L,
    val lastError: String = "",
    val latencyMs: Long = -1L,
    val reconnectFailures: Int = 0,
    val route: String = ""
)

class BridgeService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var sseJob: Job? = null
    private var resumeJob: Job? = null
    @Volatile private var activeConn: HttpURLConnection? = null
    private val notifSeq = AtomicInteger(100)
    private val receivedQueue = Channel<Pair<SavedHost,JSONObject>>(64)
    private val inFlight = ConcurrentHashMap.newKeySet<String>()
    private val pendingBusy = java.util.concurrent.atomic.AtomicBoolean(false)
    private var receiverJob: Job? = null
    private var bgClipJob: Job? = null
    private var torchOn = false


    companion object {
        const val CH_STATUS = "gb_status"
        const val CH_ALERTS = "gb_alerts"
        const val CH_PROGRESS = "gb_progress"
        const val ACTION_START = "com.glassbridge.START"
        const val ACTION_PAUSE = "com.glassbridge.PAUSE"
        const val ACTION_RESUME = "com.glassbridge.RESUME"
        const val ACTION_STOP = "com.glassbridge.STOP"
        const val ACTION_UPLOAD = "com.glassbridge.UPLOAD"
        const val ACTION_SEND_TEXT = "com.glassbridge.SEND_TEXT"
        const val ACTION_RECEIVE = "com.glassbridge.RECEIVE"

        private val _status = MutableStateFlow(ServiceStatus())
        val status: StateFlow<ServiceStatus> = _status

        fun start(ctx: Context) = ctx.startForegroundService(Intent(ctx, BridgeService::class.java).setAction(ACTION_START))
        fun pause(ctx: Context, minutes: Int) = ctx.startForegroundService(Intent(ctx, BridgeService::class.java).setAction(ACTION_PAUSE).putExtra("minutes", minutes))
        fun resume(ctx: Context) = ctx.startForegroundService(Intent(ctx, BridgeService::class.java).setAction(ACTION_RESUME))
        fun stop(ctx: Context) = ctx.startService(Intent(ctx, BridgeService::class.java).setAction(ACTION_STOP))
    }

    
    private fun hasBgClipPermission(): Boolean {
        return ContextCompat.checkSelfPermission(this, android.Manifest.permission.READ_LOGS) == PackageManager.PERMISSION_GRANTED
    }

    private fun startBackgroundClipboardWatcher() {
        bgClipJob?.cancel()
        bgClipJob = scope.launch {
            val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
            while (isActive) {
                try {
                    val host = HostStore.getActiveHost(this@BridgeService)
                    val prefs = HostStore.getPrefs(this@BridgeService)
                    if (host != null && prefs.syncOnOpen && _status.value.state == ConnectionState.CONNECTED) {
                        val clip = try { cm.primaryClip } catch (_: Exception) { null }
                        val text = clip?.takeIf { it.itemCount > 0 }?.getItemAt(0)?.coerceToText(this@BridgeService)?.toString().orEmpty()
                        if (text.isNotBlank() && text.length <= 16000 && !ClipboardGuard.isDuplicate(text)) {
                            val sens = ClipboardGuard.isSensitive(text, clip?.description)
                            BridgeApi.pushClipboard(this@BridgeService, host, text, sens, auto = true, force = false)
                        }
                    }
                } catch (_: Exception) {}
                delay(if (HostStore.getPrefs(this@BridgeService).lowPower) 3500L else 1200L)
            }
        }
    }

    private fun reportTelemetry(host: SavedHost) {
        scope.launch {
            try {
                val bm = getSystemService(Context.BATTERY_SERVICE) as BatteryManager
                val bat = bm.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY)
                val am = getSystemService(Context.AUDIO_SERVICE) as AudioManager
                val maxV = am.getStreamMaxVolume(AudioManager.STREAM_MUSIC).coerceAtLeast(1)
                val curV = (am.getStreamVolume(AudioManager.STREAM_MUSIC) * 100) / maxV
                val body = JSONObject()
                    .put("battery", bat)
                    .put("charging", bm.isCharging)
                    .put("volume", curV)
                    .put("bg_clip_ready", hasBgClipPermission())
                BridgeApi.postJson(host, "/api/phone/telemetry", body)
            } catch (_: Exception) {}
        }
    }

    private fun handlePhoneCmd(action: String, value: Any?) {
        try {
            when (action) {
                "volume" -> {
                    val pct = (value?.toString()?.toIntOrNull() ?: 50).coerceIn(0, 100)
                    val am = getSystemService(Context.AUDIO_SERVICE) as AudioManager
                    val maxV = am.getStreamMaxVolume(AudioManager.STREAM_MUSIC)
                    am.setStreamVolume(AudioManager.STREAM_MUSIC, (pct * maxV) / 100, 0)
                }
                "find_phone" -> {
                    val uri = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_RINGTONE)
                    val r = RingtoneManager.getRingtone(applicationContext, uri)
                    r?.play()
                    scope.launch { delay(5000L); try { r?.stop() } catch (_: Exception) {} }
                    postAlert("Find My Phone", "Your computer is ringing this phone!")
                }
                "flashlight" -> {
                    val cam = getSystemService(Context.CAMERA_SERVICE) as CameraManager
                    val id = cam.cameraIdList.firstOrNull() ?: return
                    torchOn = !torchOn
                    cam.setTorchMode(id, torchOn)
                }
                "open_url" -> {
                    val u = value?.toString().orEmpty()
                    if (u.startsWith("http://") || u.startsWith("https://")) {
                        startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(u)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                    }
                }
                "restart_bg_clip" -> startBackgroundClipboardWatcher()
            }
        } catch (_: Exception) {}
    }

    override fun onCreate() {
        super.onCreate()
        createChannels()
        startBackgroundClipboardWatcher()
        receiverJob = scope.launch {
            for ((host,obj) in receivedQueue) {
                val key=host.id+":"+obj.optString("transfer_id",obj.optString("filename"))
                try { receiveFile(host,obj) } finally { inFlight.remove(key) }
            }
        }
    }

    private fun setStatus(st: ServiceStatus) {
        _status.value = st
        try { TileService.requestListeningState(this, ComponentName(this, QuickClipTileService::class.java)) } catch (_: Exception) {}
        updateStatusNotif(st)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val host = HostStore.getActiveHost(this)
        when (intent?.action) {
            ACTION_STOP -> {
                resumeJob?.cancel(); sseJob?.cancel(); activeConn?.disconnect()
                _status.value = ServiceStatus(ConnectionState.DISCONNECTED, host?.name.orEmpty())
                try { TileService.requestListeningState(this, ComponentName(this, QuickClipTileService::class.java)) } catch (_: Exception) {}
                stopForeground(STOP_FOREGROUND_REMOVE)
                stopSelf()
                return START_NOT_STICKY
            }
            ACTION_PAUSE -> {
                val mins = intent.getIntExtra("minutes", 0).coerceAtLeast(0)
                resumeJob?.cancel(); sseJob?.cancel(); activeConn?.disconnect()
                val until = if (mins > 0) System.currentTimeMillis() + mins * 60_000L else 0L
                val st = ServiceStatus(ConnectionState.PAUSED, host?.name.orEmpty(), pausedUntilMs = until)
                startForeground(1, buildStatusNotif(st))
                setStatus(st)
                if (mins > 0) {
                    resumeJob = scope.launch {
                        delay(mins * 60_000L)
                        startSseLoop()
                    }
                }
                return START_STICKY
            }
            ACTION_RESUME -> {
                resumeJob?.cancel()
                val st = ServiceStatus(ConnectionState.SEARCHING, host?.name.orEmpty())
                startForeground(1, buildStatusNotif(st))
                setStatus(st)
                startSseLoop()
                return START_STICKY
            }
            ACTION_RECEIVE -> {
                startForeground(1,buildStatusNotif(_status.value))
                if(host!=null)scope.launch {
                    RouteSelector.reconnect(host);pullPending(host,force=true)
                    while(isActive && inFlight.isNotEmpty())delay(250)
                    ensureListenerOrStop()
                }else ensureListenerOrStop()
                return START_STICKY
            }
            ACTION_UPLOAD -> {
                startForeground(1, buildStatusNotif(_status.value))
                @Suppress("DEPRECATION")
                val uris = intent.getParcelableArrayListExtra<Uri>("uris") ?: arrayListOf()
                val selected=HostStore.listHosts(this).firstOrNull { it.id == intent.getStringExtra("host_id") } ?: host
                scope.launch { handleUploads(uris, selected) }
                return START_STICKY
            }
            ACTION_SEND_TEXT -> {
                val txt = intent.getStringExtra("text").orEmpty()
                startForeground(1, buildStatusNotif(_status.value))
                scope.launch {
                    val h = HostStore.listHosts(this@BridgeService).firstOrNull { it.id==intent.getStringExtra("host_id") } ?: HostStore.getActiveHost(this@BridgeService)
                    if (h != null && txt.isNotBlank()) {
                        if(RouteSelector.reconnect(h)==null){postAlert("Computer unreachable","Connect via local network or Tailscale");ensureListenerOrStop();return@launch}
                        val sens = ClipboardGuard.isSensitive(txt)
                        val shared=intent.getBooleanExtra("explicit_share",false)
                        val perms=if(shared)BridgeApi.getJson(h,"/api/info")?.optJSONObject("permissions") else null
                        val (ok,rsn)=if(shared && perms?.optBoolean("clipboard")==false){
                            val r=BridgeApi.postJson(h,"/api/share/text",JSONObject().put("text",txt)); Pair(r?.optBoolean("ok")==true,r?.optString("error") ?: "Network unavailable")
                        }else BridgeApi.pushClipboard(this@BridgeService, h, txt, sens, auto = false, force = true)
                        if (ok) postAlert("Sent to ${h.name}", if (sens) "Sensitive snippet delivered" else txt.take(90))
                        else postAlert("Not sent (${h.name})", rsn)
                    }
                    ensureListenerOrStop()
                }
                return START_STICKY
            }
            else -> {
                val init = ServiceStatus(ConnectionState.SEARCHING, host?.name.orEmpty())
                startForeground(1, buildStatusNotif(init))
                setStatus(init)
                startSseLoop()
                return START_STICKY
            }
        }
    }

    private fun ensureListenerOrStop() {
        val prefs = HostStore.getPrefs(this)
        val cur = _status.value.state
        if (cur == ConnectionState.PAUSED) return
        if (prefs.bgListener && HostStore.getActiveHost(this) != null) {
            if (sseJob?.isActive != true) startSseLoop()
        } else {
            _status.value = ServiceStatus(ConnectionState.DISCONNECTED)
            stopForeground(STOP_FOREGROUND_REMOVE)
            stopSelf()
        }
    }

    private fun startSseLoop() {
        sseJob?.cancel()
        activeConn?.disconnect()
        sseJob = scope.launch {
            var backoffMs = 700L
            var failures = 0
            while (isActive) {
                val host = HostStore.getActiveHost(this@BridgeService)
                val prefs = HostStore.getPrefs(this@BridgeService)
                if (host == null || !prefs.bgListener) {
                    setStatus(ServiceStatus(ConnectionState.DISCONNECTED))
                    return@launch
                }
                setStatus(ServiceStatus(if (prefs.lowPower) ConnectionState.SLEEPING else ConnectionState.SEARCHING, host.name, reconnectFailures = failures))
                var conn: HttpURLConnection? = null
                try {
                    var chosen=RouteSelector.reconnect(host)
                    if(chosen==null && failures>0 && failures%3==0){
                        val discovered=LanDiscovery.scan(this@BridgeService,includeSubnetSweep=false).firstOrNull{it.id==host.id}
                        if(discovered!=null){
                            chosen=RouteSelector.choose(discovered.ips,discovered.port,host.id)
                            if(chosen!=null)HostStore.updateHostIpIfKnown(this@BridgeService,host.id,chosen.ip,discovered.port,discovered.ips)
                        }
                    }
                    val route=chosen ?: throw java.net.ConnectException("No reachable saved route")
                    RouteSelector.set(host,route.ip)
                    val lat=route.latency
                    val dev = URLEncoder.encode(Build.MODEL ?: "Android", "UTF-8")
                    val url = URL("${host.baseUrl}/api/events?kind=android&device=$dev")
                    conn = (url.openConnection() as HttpURLConnection).apply {
                        instanceFollowRedirects=false
                        connectTimeout = 5000
                        readTimeout = 40000
                        setRequestProperty("Authorization", "Bearer ${host.token}")
                        setRequestProperty("Accept", "text/event-stream")
                    }
                    activeConn = conn
                    val rc = conn.responseCode
                    when (rc) {
                        200 -> {
                            backoffMs = 700L
                            failures = 0
                            setStatus(ServiceStatus(ConnectionState.CONNECTED,host.name,latencyMs=lat,route=if(route.internet)"Internet · Tailscale" else "Local · ${route.ip}"))
                            scope.launch { pullPending(host); reportTelemetry(host) }
                            var lastPending=System.currentTimeMillis()
                            val reader = BufferedReader(InputStreamReader(conn.inputStream, Charsets.UTF_8))
                            var ev = ""
                            val buf = StringBuilder()
                            while (isActive) {
                                val line = reader.readLine() ?: break
                                if(System.currentTimeMillis()-lastPending>30000L){
                                    lastPending=System.currentTimeMillis()
                                    scope.launch { pullPending(host) }
                                }
                                when {
                                    line.startsWith("event:") -> ev = line.substring(6).trim()
                                    line.startsWith("data:") -> buf.append(line.substring(5).trim())
                                    line.isEmpty() && buf.isNotEmpty() -> {
                                        handleEvent(host, ev, buf.toString())
                                        ev = ""; buf.setLength(0)
                                    }
                                }
                            }
                        }
                        401 -> {
                            setStatus(ServiceStatus(ConnectionState.ERROR, host.name, lastError = "Device revoked — pair again", reconnectFailures = ++failures))
                            return@launch
                        }
                        503 -> {
                            setStatus(ServiceStatus(ConnectionState.PAUSED, host.name, lastError = "Paused on ${host.name}"))
                            backoffMs = 8000L
                        }
                        else -> failures++
                    }
                } catch (_: CancellationException) {
                    return@launch
                } catch (e: Exception) {
                    failures++
                    setStatus(ServiceStatus(ConnectionState.ERROR, host.name, lastError = e.message?.take(60) ?: "Reconnecting", reconnectFailures = failures))
                } finally {
                    if(activeConn === conn) activeConn=null
                    conn?.disconnect()
                }
                if (!prefs.autoReconnect) {
                    setStatus(ServiceStatus(ConnectionState.DISCONNECTED, host.name))
                    return@launch
                }
                // Exponential backoff; no background subnet sweep.
                val cap = if (prefs.lowPower) 60_000L else 15_000L
                delay(backoffMs.coerceAtMost(cap))
                backoffMs = (backoffMs * 2).coerceAtMost(cap)
            }
        }
    }

    private fun handleEvent(host: SavedHost, event: String, raw: String) {
        val prefs = HostStore.getPrefs(this)
        val obj = try { JSONObject(raw) } catch (_: Exception) { return }
        when (event) {
            "files" -> { offerFile(host,obj) }
            "state" -> {
                if(!obj.optBoolean("pause_transfers",false)) scope.launch { pullPending(host) }
            }
            "clipboard" -> {
                val myId = HostStore.getClientDeviceId(this)
                if (obj.optString("origin_id") == myId || obj.optString("source") != "pc") return
                val text = obj.optString("text")
                val eid = obj.optString("event_id")
                val sensitive = obj.optBoolean("sensitive", false) || ClipboardGuard.isSensitive(text)
                if (text.isBlank() || ClipboardGuard.isDuplicate(text, eid)) return
                if (sensitive && prefs.blockSensitiveSync) return
                ClipboardGuard.record(text, eid)
                if (prefs.autoCopyClip) {
                    try {
                        val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                        cm.setPrimaryClip(ClipData.newPlainText("GlassBridge", text))
                    } catch (_: Exception) {}
                }
                if (prefs.notifyClips) {
                    val cid = notifSeq.incrementAndGet()
                    val copyIntent = Intent(this, ClipCopyReceiver::class.java).putExtra("text", text).putExtra("event_id", eid)
                    val copyPi = PendingIntent.getBroadcast(this, cid, copyIntent, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
                    val display = if (sensitive) "Sensitive item from ${host.name} (tap Copy)" else text.take(120)
                    val n = NotificationCompat.Builder(this, CH_ALERTS)
                        .setSmallIcon(R.drawable.ic_bridge_tile)
                        .setContentTitle("Clipboard · ${host.name}")
                        .setContentText(display)
                        .apply { if (!sensitive) setStyle(NotificationCompat.BigTextStyle().bigText(text.take(500))) }
                        .setVisibility(if (sensitive) NotificationCompat.VISIBILITY_SECRET else NotificationCompat.VISIBILITY_PRIVATE)
                        .addAction(0, "Copy", copyPi)
                        .setAutoCancel(true)
                        .setPriority(NotificationCompat.PRIORITY_HIGH)
                        .build()
                    nm().notify(cid, n)
                }
            }
            "phone_cmd" -> {
                handlePhoneCmd(obj.optString("action"), obj.opt("value"))
            }
            "notif_reply" -> {
                val key = obj.optString("key")
                val text = obj.optString("text")
                if (key.isNotBlank() && text.isNotBlank()) {
                    PhoneNotificationListener.replyToNotification(key, text)
                }
            }
            "notif_dismiss" -> {
                val key = obj.optString("key")
                if (key.isNotBlank()) {
                    PhoneNotificationListener.dismissNotification(key)
                }
            }
            "low_power" -> {
                val en = obj.optBoolean("enabled", false)
                val curPrefs = HostStore.getPrefs(this)
                HostStore.savePrefs(this, curPrefs.copy(lowPower = en))
            }
            "disconnect" -> {
                activeConn?.disconnect()
            }
            "ping" -> {
                if (obj.optString("target") == "phone") postAlert("Ping from ${host.name}", "Your computer is looking for this phone.")
            }
        }
    }

    private fun offerFile(host: SavedHost,obj: JSONObject,force:Boolean=false) {
        if(obj.optString("direction")!="to_phone" || obj.optString("transfer_id").isBlank() || !obj.optString("url").startsWith("/api/download/to_phone/")) return
        if(!force && !HostStore.getPrefs(this).autoSaveFiles)return
        val key=host.id+":"+obj.optString("transfer_id")
        if(inFlight.add(key) && !receivedQueue.trySend(host to obj).isSuccess)inFlight.remove(key)
    }

    private fun pullPending(host:SavedHost,force:Boolean=false) {
        if(!force && !HostStore.getPrefs(this).autoSaveFiles)return
        if(!pendingBusy.compareAndSet(false,true))return
        try {
            val result=BridgeApi.getJson(host,"/api/transfers/pending") ?: return
            val arr=result.optJSONArray("items") ?: return
            for(i in 0 until arr.length())arr.optJSONObject(i)?.let{offerFile(host,it,force)}
        } finally {pendingBusy.set(false)}
    }

    private fun receiveFile(host:SavedHost,obj:JSONObject) {
        val tid=obj.optString("transfer_id");val fname=obj.optString("filename")
        if(fname.isBlank()||tid.isBlank())return
        // Only acknowledge after MediaStore finalized. A failed ACK does not redownload.
        val completed=getSharedPreferences("gb_completed",Context.MODE_PRIVATE)
        val key=host.id+":"+tid
        if(!completed.getBoolean(key,false)){
            val pid=notifSeq.incrementAndGet()
            postProgress(pid,"Receiving $fname",0)
            val savedUri=BridgeApi.downloadToDownloads(this,host,obj.optString("url"),fname){pct->postProgress(pid,"Receiving $fname · $pct%",pct)}
            nm().cancel(pid)
            if(savedUri==null){postAlert("Transfer interrupted","$fname will retry when connected.");return}
            completed.edit().putBoolean(key,true).apply()
            if(HostStore.getPrefs(this).notifyFiles){
                val open=Intent(Intent.ACTION_VIEW).apply {
                    setDataAndType(savedUri,contentResolver.getType(savedUri) ?: "*/*")
                    addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
                }
                val pi=PendingIntent.getActivity(this,pid,open,PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
                postAlert("Saved to Downloads/GlassBridge",fname,pi)
            }
        }
        val ack=BridgeApi.postJson(host,"/api/files/ack",JSONObject().put("transfer_id",tid))
        if(ack?.optBoolean("ok")==true && completed.all.size>2000){
            val edit=completed.edit(); completed.all.keys.filter{it!=key}.take(500).forEach{edit.remove(it)};edit.apply()
        }
    }

    private suspend fun handleUploads(uris:List<Uri>,host:SavedHost?) {
        if (host == null) {
            postAlert("GlassBridge", "Pair a computer in GlassBridge first.")
            ensureListenerOrStop(); return
        }
        if(RouteSelector.reconnect(host)==null){
            postAlert("Computer unreachable","Check network or Tailscale, then share again.")
            ensureListenerOrStop(); return
        }
        val pid = notifSeq.incrementAndGet()
        var okCount = 0
        var lastErr = ""
        uris.forEachIndexed { idx, uri ->
            val (name, _) = BridgeApi.resolveMeta(this, uri)
            val label = "Sending (${idx + 1}/${uris.size}) $name"
            postProgress(pid, label, 0)
            val (ok, msg) = BridgeApi.uploadUri(this, host, uri) { pct -> postProgress(pid, "$label · $pct%", pct) }
            if (ok) okCount++ else lastErr = msg
        }
        nm().cancel(pid)
        postAlert(
            if (okCount == uris.size) "Sent to ${host.name}" else "Transfer issue (${host.name})",
            if (okCount == uris.size) "$okCount file(s) delivered" else "$okCount/${uris.size} sent · $lastErr"
        )
        ensureListenerOrStop()
    }

    private fun nm() = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager

    private fun createChannels() {
        val m = nm()
        m.createNotificationChannel(NotificationChannel(CH_STATUS, "Connection Status", NotificationManager.IMPORTANCE_MIN).apply { setShowBadge(false) })
        m.createNotificationChannel(NotificationChannel(CH_PROGRESS, "Live File Transfers", NotificationManager.IMPORTANCE_LOW))
        m.createNotificationChannel(NotificationChannel(CH_ALERTS, "Received Files & Clipboard", NotificationManager.IMPORTANCE_HIGH))
    }

    private fun buildStatusNotif(st: ServiceStatus): Notification {
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        val stop = PendingIntent.getService(this, 1, Intent(this, BridgeService::class.java).setAction(ACTION_STOP), PendingIntent.FLAG_IMMUTABLE)
        val midIntent = if (st.state == ConnectionState.PAUSED) {
            Intent(this, BridgeService::class.java).setAction(ACTION_RESUME)
        } else {
            Intent(this, BridgeService::class.java).setAction(ACTION_PAUSE).putExtra("minutes", 30)
        }
        val midPi = PendingIntent.getService(this, 2, midIntent, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val text = when (st.state) {
            ConnectionState.CONNECTED -> "Connected · ${st.hostName}"
            ConnectionState.PAUSED -> if (st.lastError.isNotBlank()) st.lastError else "Paused"
            ConnectionState.SLEEPING -> "Low-power standby · ${st.hostName}"
            ConnectionState.SEARCHING -> "Searching for ${st.hostName.ifBlank { "computer" }}…"
            ConnectionState.ERROR -> st.lastError.ifBlank { "Reconnecting…" }
            ConnectionState.DISCONNECTED -> "Disconnected"
        }
        return NotificationCompat.Builder(this, CH_STATUS)
            .setSmallIcon(R.drawable.ic_bridge_tile)
            .setContentTitle("GlassBridge")
            .setContentText(text)
            .setOngoing(true)
            .setContentIntent(open)
            .addAction(0, if (st.state == ConnectionState.PAUSED) "Resume" else "Pause 30m", midPi)
            .addAction(0, "Disconnect", stop)
            .build()
    }

    private fun updateStatusNotif(st: ServiceStatus) = nm().notify(1, buildStatusNotif(st))

    private fun postProgress(id: Int, title: String, pct: Int) {
        val n = NotificationCompat.Builder(this, CH_PROGRESS)
            .setSmallIcon(R.drawable.ic_bridge_tile)
            .setContentTitle(title)
            .setProgress(100, pct, pct == 0)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .build()
        nm().notify(id, n)
    }

    private fun postAlert(title: String, body: String, pi: PendingIntent? = null) {
        val id = notifSeq.incrementAndGet()
        val b = NotificationCompat.Builder(this, CH_ALERTS)
            .setSmallIcon(R.drawable.ic_bridge_tile)
            .setContentTitle(title)
            .setContentText(body)
            .setAutoCancel(true)
            .setPriority(NotificationCompat.PRIORITY_HIGH)
        if (pi != null) { b.setContentIntent(pi); b.addAction(0, "Open", pi) }
        nm().notify(id, b.build())
    }

    override fun onDestroy() {
        activeConn?.disconnect()
        scope.cancel()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null
}
