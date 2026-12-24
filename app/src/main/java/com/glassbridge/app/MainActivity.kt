package com.glassbridge.app

import android.Manifest
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.core.*
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.rotate
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import com.journeyapps.barcodescanner.ScanContract
import com.journeyapps.barcodescanner.ScanOptions

class MainActivity : ComponentActivity() {
    private val pendingQr = mutableStateOf<PairingRequest?>(null)
    private lateinit var cm: ClipboardManager
    private val clipListener = ClipboardManager.OnPrimaryClipChangedListener {
        if (hasWindowFocus()) syncForegroundClipboard()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
        handleDeepLink(intent)
        if (Build.VERSION.SDK_INT >= 33 &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 10)
        }
        setContent {
            MaterialTheme(colorScheme = darkColorScheme(primary = Color(0xFF0A84FF), background = Color(0xFF0B0D13))) {
                GlassBridgeScreen(
                    incomingQr = pendingQr.value,
                    onConsumeQr = { pendingQr.value = null }
                )
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleDeepLink(intent)
    }

    private fun handleDeepLink(intent: Intent?) {
        val req = PairingUri.parse(intent?.data) ?: return
        pendingQr.value = req
    }

    override fun onResume() {
        super.onResume()
        try { cm.addPrimaryClipChangedListener(clipListener) } catch (_: Exception) {}
    }

    override fun onPause() {
        try { cm.removePrimaryClipChangedListener(clipListener) } catch (_: Exception) {}
        super.onPause()
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus) syncForegroundClipboard()
    }

    private fun syncForegroundClipboard() {
        val prefs = HostStore.getPrefs(this)
        if (!prefs.syncOnOpen) return
        val st = BridgeService.status.value.state
        if (st == ConnectionState.PAUSED || st == ConnectionState.DISCONNECTED) return
        val host = HostStore.getActiveHost(this) ?: return
        val clip = try { cm.primaryClip } catch (_: Exception) { null } ?: return
        if (clip.itemCount <= 0) return
        val text = clip.getItemAt(0).coerceToText(this)?.toString().orEmpty()
        if (text.isBlank() || text.length > 16000 || ClipboardGuard.isDuplicate(text)) return
        val sensitive = ClipboardGuard.isSensitive(text, clip.description)
        CoroutineScope(Dispatchers.IO).launch {
            val (ok, rsn) = BridgeApi.pushClipboard(applicationContext, host, text, sensitive, auto = true, force = false)
            if (ok && rsn == "sent") {
                withContext(Dispatchers.Main) {
                    Toast.makeText(applicationContext, "Synced clipboard → ${host.name}", Toast.LENGTH_SHORT).show()
                }
            }
        }
    }
}

@Composable
fun GlassCard(modifier: Modifier = Modifier, content: @Composable ColumnScope.() -> Unit) {
    Column(
        modifier = modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(18.dp))
            .background(Color(0x12FFFFFF))
            .border(1.dp, Color(0x1FFFFFFF), RoundedCornerShape(18.dp))
            .padding(16.dp),
        content = content
    )
}

@Composable
fun ToggleItem(
    title: String,
    sub: String,
    checked: Boolean,
    onChange: (Boolean) -> Unit
) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .padding(vertical = 7.dp),
        horizontalArrangement = Arrangement.SpaceBetween,
        verticalAlignment = Alignment.CenterVertically
    ) {
        Column(Modifier.weight(1f).padding(end = 12.dp)) {
            Text(title, color = Color.White, fontSize = 13.5.sp, fontWeight = FontWeight.Medium)
            Text(sub, color = Color(0x88CBD5E1), fontSize = 11.2.sp)
        }
        Switch(checked = checked, onCheckedChange = onChange)
    }
}

@Composable
fun NearbyRadar(scanning: Boolean, foundCount: Int, onTap: () -> Unit) {
    val inf = rememberInfiniteTransition(label = "radar")
    val angle by inf.animateFloat(0f, 360f, infiniteRepeatable(tween(2100, easing = LinearEasing)), label = "sweep")
    val pulse by inf.animateFloat(0.25f, 1f, infiniteRepeatable(tween(1500, easing = FastOutSlowInEasing)), label = "pulse")
    Box(
        modifier = Modifier.fillMaxWidth().height(136.dp).clickable { onTap() },
        contentAlignment = Alignment.Center
    ) {
        Canvas(modifier = Modifier.size(126.dp)) {
            val r = size.minDimension / 2f
            val c = Offset(r, r)
            listOf(0.35f, 0.67f, 1f).forEach { f ->
                drawCircle(Color(0x2E94A3B8), radius = r * f, center = c, style = Stroke(width = 1.2.dp.toPx()))
            }
            if (scanning) {
                drawCircle(Color(0xFF0A84FF).copy(alpha = (1f - pulse) * 0.55f), radius = r * pulse, center = c, style = Stroke(width = 2.dp.toPx()))
                rotate(angle, pivot = c) {
                    drawArc(
                        brush = Brush.sweepGradient(listOf(Color.Transparent, Color(0x660A84FF))),
                        startAngle = 0f,
                        sweepAngle = 80f,
                        useCenter = true
                    )
                }
            }
            drawCircle(if (foundCount > 0) Color(0xFF30D158) else Color(0xFF0A84FF), radius = 6.dp.toPx(), center = c)
        }
        Text(
            text = if (scanning) "Scanning Wi-Fi & Hotspot…" else "Tap radar to scan",
            color = Color(0xBBCBD5E1),
            fontSize = 11.5.sp,
            modifier = Modifier.align(Alignment.BottomCenter)
        )
    }
}

@Composable
fun GlassBridgeScreen(incomingQr: PairingRequest?, onConsumeQr: () -> Unit) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val svcStatus by BridgeService.status.collectAsState()
    var saved by remember { mutableStateOf(HostStore.listHosts(ctx)) }
    var active by remember { mutableStateOf(HostStore.getActiveHost(ctx)) }
    var discovered by remember { mutableStateOf<List<DiscoveredHost>>(emptyList()) }
    var prefs by remember { mutableStateOf(HostStore.getPrefs(ctx)) }
    var scanning by remember { mutableStateOf(false) }
    var showPauseDialog by remember { mutableStateOf(false) }
    var manualIp by remember { mutableStateOf("") }
    var manualPort by remember { mutableStateOf("8765") }
    var pinText by remember { mutableStateOf("") }
    var pairingTarget by remember { mutableStateOf<DiscoveredHost?>(null) }
    var pairingBusy by remember { mutableStateOf(false) }
    var clipDraft by remember { mutableStateOf("") }
    var tab by remember { mutableIntStateOf(0) }
    var scannedQr by remember { mutableStateOf<PairingRequest?>(null) }
    var pairError by remember { mutableStateOf("") }
    val qrLauncher = rememberLauncherForActivityResult(ScanContract()) { result ->
        if (result.contents != null) {
            scannedQr = PairingUri.parse(Uri.parse(result.contents))
            if (scannedQr == null) Toast.makeText(ctx, "Not a GlassBridge pairing QR", Toast.LENGTH_LONG).show()
            else { tab = 2; pairError = "" }
        }
    }
    fun launchQr() {
        qrLauncher.launch(ScanOptions().apply {
            setDesiredBarcodeFormats(ScanOptions.QR_CODE)
            setPrompt("Scan GlassBridge QR on your computer")
            setBeepEnabled(false)
            setOrientationLocked(false)
        })
    }

    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris: List<Uri> ->
        if (uris.isNotEmpty()) {
            val svc = Intent(ctx, BridgeService::class.java)
                .setAction(BridgeService.ACTION_UPLOAD)
                .putParcelableArrayListExtra("uris", ArrayList(uris))
                .putExtra("host_id", active?.id.orEmpty())
            ctx.startForegroundService(svc)
            Toast.makeText(ctx, "Sending ${uris.size} file(s)…", Toast.LENGTH_SHORT).show()
        }
    }

    fun startScan() {
        if (scanning) return
        scope.launch {
            scanning = true
            discovered = LanDiscovery.scan(ctx, includeSubnetSweep = true)
            saved = HostStore.listHosts(ctx)
            active = HostStore.getActiveHost(ctx)
            scanning = false
        }
    }

    LaunchedEffect(Unit) {
        if (prefs.bgListener && active != null && svcStatus.state == ConnectionState.DISCONNECTED) {
            BridgeService.start(ctx)
        }
        // No battery-expensive network sweep on every launch. Scan only on request.
    }

    val stateColor = when (svcStatus.state) {
        ConnectionState.CONNECTED -> Color(0xFF30D158)
        ConnectionState.SEARCHING -> Color(0xFF0A84FF)
        ConnectionState.PAUSED, ConnectionState.SLEEPING -> Color(0xFFFFD60A)
        ConnectionState.ERROR -> Color(0xFFFF453A)
        ConnectionState.DISCONNECTED -> Color(0xFF64748B)
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(Brush.verticalGradient(listOf(Color(0xFF0D111C), Color(0xFF0B0D13), Color(0xFF080A0F))))
            .statusBarsPadding()
            .navigationBarsPadding()
    ) {
        // Header with interactive State Pill
        Row(
            modifier = Modifier.fillMaxWidth().padding(horizontal = 20.dp, vertical = 14.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween
        ) {
            Column(Modifier.weight(1f)) {
                Text("GlassBridge", color = Color.White, fontSize = 19.sp, fontWeight = FontWeight.Bold)
                Text(
                    active?.let { "${it.name} · ${svcStatus.route.ifBlank { RouteSelector.route(it) }}" } ?: "No computer paired",
                    color = Color(0x99CBD5E1),
                    fontSize = 12.sp
                )
            }
            Row(
                modifier = Modifier
                    .clip(RoundedCornerShape(999.dp))
                    .background(Color(0x18FFFFFF))
                    .border(1.dp, Color(0x28FFFFFF), RoundedCornerShape(999.dp))
                    .clickable { showPauseDialog = true }
                    .padding(horizontal = 12.dp, vertical = 7.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(7.dp)
            ) {
                Box(Modifier.size(8.dp).clip(CircleShape).background(stateColor))
                Text(
                    svcStatus.state.name.lowercase().replaceFirstChar { it.uppercase() },
                    color = Color.White,
                    fontSize = 12.sp,
                    fontWeight = FontWeight.SemiBold
                )
            }
        }

        Column(
            modifier = Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp)
        ) {
            if (tab == 0) {
                GlassCard {
                    Row(Modifier.fillMaxWidth(),horizontalArrangement=Arrangement.SpaceBetween,verticalAlignment=Alignment.CenterVertically){
                        Text("Quick Transfer",color=Color.White,fontWeight=FontWeight.SemiBold,fontSize=14.sp)
                        TextButton(onClick={launchQr()}){Text("Scan QR")}
                    }
                    Spacer(Modifier.height(10.dp))
                    Button(
                        onClick = { picker.launch(arrayOf("*/*")) },
                        enabled = active != null,
                        modifier = Modifier.fillMaxWidth().height(46.dp),
                        shape = RoundedCornerShape(13.dp)
                    ) { Text("Send Photos / Videos / Files", fontWeight = FontWeight.SemiBold) }
                    Spacer(Modifier.height(6.dp))
                    Text("Tip: You can also share directly from Gallery or Files → Send to GlassBridge.", color = Color(0x88CBD5E1), fontSize = 11.5.sp)
                }

                GlassCard {
                    Text("Incoming files",fontWeight=FontWeight.SemiBold,color=Color.White)
                    Text("Retry any files queued while you were offline.",color=Color(0x99CBD5E1),fontSize=11.sp)
                    OutlinedButton(onClick={
                        active?.let { h ->
                            scope.launch(Dispatchers.IO){
                                val pending=BridgeApi.getJson(h,"/api/transfers/pending")?.optJSONArray("items")
                                withContext(Dispatchers.Main){
                                    if(pending==null) Toast.makeText(ctx,"No connection or file permission",Toast.LENGTH_SHORT).show()
                                    else {
                                        val svc=Intent(ctx,BridgeService::class.java).setAction(BridgeService.ACTION_RECEIVE)
                                        ctx.startForegroundService(svc)
                                        Toast.makeText(ctx,"${pending.length()} file(s) waiting",Toast.LENGTH_SHORT).show()
                                    }
                                }
                            }
                        }
                    },enabled=active!=null,modifier=Modifier.fillMaxWidth()){Text("Receive queued files")}
                }
                UniversalNotes(active)
                GlassCard {
                    Text("Universal Clipboard", color = Color.White, fontWeight = FontWeight.SemiBold, fontSize = 14.sp)
                    Spacer(Modifier.height(4.dp))
                    Text(
                        "Auto when app is opened · 1-tap via Quick Settings tile or highlight text → Send to GlassBridge. Android restricts silent background clipboard reads.",
                        color = Color(0x88CBD5E1),
                        fontSize = 11.sp,
                        lineHeight = 15.sp
                    )
                    Spacer(Modifier.height(10.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth()) {
                        OutlinedButton(
                            onClick = {
                                val h = active ?: return@OutlinedButton
                                scope.launch(Dispatchers.IO) {
                                    val r = BridgeApi.getJson(h, "/api/clipboard")
                                    val t = r?.optString("current").orEmpty()
                                    withContext(Dispatchers.Main) {
                                        if (t.isNotBlank()) {
                                            ClipboardGuard.record(t)
                                            val cm = ctx.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                                            cm.setPrimaryClip(ClipData.newPlainText("GlassBridge", t))
                                            clipDraft = t
                                            Toast.makeText(ctx, "Copied from ${h.name}", Toast.LENGTH_SHORT).show()
                                        } else Toast.makeText(ctx, "Computer clipboard empty", Toast.LENGTH_SHORT).show()
                                    }
                                }
                            },
                            enabled = active != null,
                            modifier = Modifier.weight(1f),
                            shape = RoundedCornerShape(12.dp)
                        ) { Text("Pull Clip") }
                        OutlinedButton(
                            onClick = {
                                val h = active ?: return@OutlinedButton
                                val cm = ctx.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                                val clip = cm.primaryClip
                                val t = clip?.takeIf { it.itemCount > 0 }?.getItemAt(0)?.coerceToText(ctx)?.toString().orEmpty()
                                if (t.isBlank()) Toast.makeText(ctx, "Phone clipboard empty", Toast.LENGTH_SHORT).show()
                                else scope.launch(Dispatchers.IO) {
                                    val (ok, rsn) = BridgeApi.pushClipboard(ctx, h, t, ClipboardGuard.isSensitive(t, clip?.description), auto = false, force = true)
                                    withContext(Dispatchers.Main) { Toast.makeText(ctx, if (ok) "Sent to ${h.name}!" else "Failed: $rsn", Toast.LENGTH_SHORT).show() }
                                }
                            },
                            enabled = active != null,
                            modifier = Modifier.weight(1f),
                            shape = RoundedCornerShape(12.dp)
                        ) { Text("Push Clip") }
                    }
                    Spacer(Modifier.height(8.dp))
                    OutlinedTextField(
                        value = clipDraft,
                        onValueChange = { clipDraft = it },
                        placeholder = { Text("Type or paste text, note, or URL…") },
                        modifier = Modifier.fillMaxWidth(),
                        shape = RoundedCornerShape(13.dp),
                        minLines = 2
                    )
                    Spacer(Modifier.height(8.dp))
                    Button(
                        onClick = {
                            val h = active ?: return@Button
                            val t = clipDraft.trim()
                            if (t.isEmpty()) return@Button
                            scope.launch(Dispatchers.IO) {
                                val (ok, rsn) = BridgeApi.pushClipboard(ctx, h, t, ClipboardGuard.isSensitive(t), auto = false, force = true)
                                withContext(Dispatchers.Main) {
                                    if (ok) {
                                        clipDraft = ""
                                        Toast.makeText(ctx, if (rsn == "opened") "Opened link on ${h.name}" else "Sent!", Toast.LENGTH_SHORT).show()
                                    } else {
                                        Toast.makeText(ctx, "Failed: $rsn", Toast.LENGTH_SHORT).show()
                                    }
                                }
                            }
                        },
                        enabled = active != null,
                        modifier = Modifier.align(Alignment.End),
                        shape = RoundedCornerShape(11.dp)
                    ) { Text("Send") }
                }

                GlassCard {
                    Text("Quick Media & Power", color = Color.White, fontWeight = FontWeight.SemiBold, fontSize = 14.sp)
                    Spacer(Modifier.height(8.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth()) {
                        listOf("prev" to "Prev", "play_pause" to "Play/Pause", "next" to "Next").forEach { (act, lbl) ->
                            OutlinedButton(
                                onClick = {
                                    val h = active ?: return@OutlinedButton
                                    scope.launch(Dispatchers.IO) { BridgeApi.postJson(h, "/api/media", JSONObject().put("action", act)) }
                                },
                                enabled = active != null,
                                modifier = Modifier.weight(1f),
                                shape = RoundedCornerShape(11.dp),
                                contentPadding = PaddingValues(vertical = 10.dp)
                            ) { Text(lbl, fontSize = 12.sp) }
                        }
                    }
                    Spacer(Modifier.height(8.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth()) {
                        OutlinedButton(
                            onClick = {
                                active?.let { h ->
                                    scope.launch(Dispatchers.IO) { BridgeApi.postJson(h, "/api/power", JSONObject().put("action", "screenshot")) }
                                    Toast.makeText(ctx, "Capturing…", Toast.LENGTH_SHORT).show()
                                }
                            },
                            enabled = active != null,
                            modifier = Modifier.weight(1f),
                            shape = RoundedCornerShape(11.dp)
                        ) { Text("Shot PC", fontSize = 12.sp) }
                        OutlinedButton(
                            onClick = {
                                active?.let { h ->
                                    scope.launch(Dispatchers.IO) { BridgeApi.postJson(h, "/api/power", JSONObject().put("action", "screen_off")) }
                                }
                            },
                            enabled = active != null,
                            modifier = Modifier.weight(1f),
                            shape = RoundedCornerShape(11.dp)
                        ) { Text("Sleep", fontSize = 12.sp) }
                        OutlinedButton(
                            onClick = {
                                active?.let { h ->
                                    scope.launch(Dispatchers.IO) { BridgeApi.postJson(h, "/api/power", JSONObject().put("action", "lock")) }
                                }
                            },
                            enabled = active != null,
                            modifier = Modifier.weight(1f),
                            shape = RoundedCornerShape(11.dp)
                        ) { Text("Lock", fontSize = 12.sp) }
                    }
                }
            } else if (tab == 1) {
                RemoteTrackpad(host = active)
            } else if (tab == 2) {
                GlassCard {
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                        Text("Find Nearby Devices", color = Color.White, fontWeight = FontWeight.SemiBold, fontSize = 14.sp)
                        TextButton(onClick = { startScan() }) { Text(if (scanning) "Scanning…" else "Scan") }
                    }
                    Button(onClick = { launchQr() }, modifier = Modifier.fillMaxWidth()) { Text("Scan QR code") }
                    Text("Works locally or through Tailscale when both devices are connected to an authorized tailnet.", color=Color(0x99CBD5E1),fontSize=11.sp)
                    NearbyRadar(scanning = scanning, foundCount = discovered.size, onTap = { startScan() })
                    if (discovered.isNotEmpty()) {
                        Spacer(Modifier.height(8.dp))
                        discovered.forEach { d ->
                            val isSaved = saved.any { it.id == d.id }
                            Row(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .padding(vertical = 4.dp)
                                    .clip(RoundedCornerShape(12.dp))
                                    .background(Color(0x0EFFFFFF))
                                    .clickable {
                                        if (isSaved) {
                                            HostStore.setActiveHost(ctx,d.id)
                                            scope.launch {
                                                val route=RouteSelector.choose(d.ips,d.port,d.id)
                                                if(route!=null){
                                                    HostStore.updateHostIpIfKnown(ctx,d.id,route.ip,d.port,d.ips)
                                                    active=HostStore.getActiveHost(ctx)
                                                    active?.let { RouteSelector.set(it,route.ip) }
                                                    BridgeService.start(ctx)
                                                } else Toast.makeText(ctx,"Computer isn't reachable",Toast.LENGTH_SHORT).show()
                                            }
                                        } else {
                                            pairingTarget = d
                                            pinText = ""
                                        }
                                    }
                                    .padding(12.dp),
                                horizontalArrangement = Arrangement.SpaceBetween,
                                verticalAlignment = Alignment.CenterVertically
                            ) {
                                Column {
                                    Text(d.name, color = Color.White, fontWeight = FontWeight.SemiBold)
                                    Text("${d.platform} · ${d.ip} · via ${d.via}", color = Color(0x99CBD5E1), fontSize = 11.5.sp)
                                }
                                Text(if (isSaved) "Connect" else "Pair", color = Color(0xFF38BDF8), fontWeight = FontWeight.SemiBold, fontSize = 13.sp)
                            }
                        }
                    } else if (!scanning) {
                        Text("Tip: Open your camera and scan the QR code in GlassBridge on Windows/Mac, or enter the IP below.", color = Color(0x88CBD5E1), fontSize = 11.5.sp)
                    }
                }

                GlassCard {
                    Text("Paired Computers (Windows & Mac)", color = Color.White, fontWeight = FontWeight.SemiBold, fontSize = 14.sp)
                    Spacer(Modifier.height(8.dp))
                    if (saved.isEmpty()) {
                        Text("None paired yet.", color = Color(0x88CBD5E1), fontSize = 12.sp)
                    } else saved.forEach { h ->
                        val isAct = h.id == active?.id
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .padding(vertical = 4.dp)
                                .clip(RoundedCornerShape(12.dp))
                                .background(if (isAct) Color(0x280A84FF) else Color(0x0DFFFFFF))
                                .clickable {
                                    HostStore.setActiveHost(ctx, h.id)
                                    active = h
                                    BridgeService.start(ctx)
                                    Toast.makeText(ctx, "Switched to ${h.name}", Toast.LENGTH_SHORT).show()
                                }
                                .padding(12.dp),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.CenterVertically
                        ) {
                            Column {
                                Text(h.name, color = Color.White, fontWeight = FontWeight.SemiBold, fontSize = 14.sp)
                                Text("${h.platform} · ${h.ip}:${h.port}", color = Color(0x99CBD5E1), fontSize = 11.5.sp)
                            }
                            TextButton(onClick = {
                                HostStore.removeHost(ctx, h.id)
                                saved = HostStore.listHosts(ctx)
                                active = HostStore.getActiveHost(ctx)
                            }) { Text("Remove", fontSize = 12.sp, color = Color(0xFFFF6961)) }
                        }
                    }
                }

                GlassCard {
                    Text("Manual Fallback", color = Color.White, fontWeight = FontWeight.SemiBold, fontSize = 14.sp)
                    Spacer(Modifier.height(8.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        OutlinedTextField(value = manualIp, onValueChange = { manualIp = it }, label = { Text("IP address") }, modifier = Modifier.weight(2f), singleLine = true)
                        OutlinedTextField(value = manualPort, onValueChange = { manualPort = it }, label = { Text("Port") }, modifier = Modifier.weight(1f), singleLine = true)
                    }
                    Spacer(Modifier.height(6.dp))
                    OutlinedTextField(value = pinText, onValueChange = { pinText = it }, label = { Text("One-time 6-digit code") }, modifier = Modifier.fillMaxWidth(), singleLine = true)
                    Spacer(Modifier.height(8.dp))
                    Button(
                        enabled = !pairingBusy,
                        onClick = {
                            val ip = manualIp.trim()
                            val port = manualPort.toIntOrNull() ?: 8765
                            val code = pinText.trim()
                            if (!RouteSelector.validIp(ip) || port !in 1..65535 || code.length<6) {
                                Toast.makeText(ctx,"Enter the PC's private IPv4/Tailscale address and current code",Toast.LENGTH_LONG).show()
                                return@Button
                            }
                            pairingBusy = true
                            scope.launch(Dispatchers.IO) {
                                val (ok, obj) = BridgeApi.exchangePairCode(ctx, ip, port, code)
                                withContext(Dispatchers.Main) {
                                    pairingBusy = false
                                    if (ok && obj.optString("token").isNotBlank()) {
                                        val h = SavedHost(obj.optString("host_id", ip), obj.optString("device_name", ip), obj.optString("platform", "computer"), ip, port, obj.optString("token"), jsonIps(obj))
                                        HostStore.upsertHost(ctx, h)
                                        saved = HostStore.listHosts(ctx)
                                        active = h
                                        manualIp = ""
                                        pinText = ""
                                        BridgeService.start(ctx)
                                        Toast.makeText(ctx, "Paired with ${h.name}!", Toast.LENGTH_SHORT).show()
                                    } else {
                                        Toast.makeText(ctx, obj.optString("error", "Pairing failed"), Toast.LENGTH_LONG).show()
                                    }
                                }
                            }
                        },
                        modifier = Modifier.align(Alignment.End)
                    ) { Text(if (pairingBusy) "Pairing…" else "Pair & Save") }
                }
            } else {
                GlassCard {
                    Text("Sync & Privacy Toggles", color = Color.White, fontWeight = FontWeight.SemiBold, fontSize = 14.sp)
                    ToggleItem("Auto-Sync Clip When App Opens", "Pushes new Android clipboard on foreground focus", prefs.syncOnOpen) { v ->
                        prefs = prefs.copy(syncOnOpen = v)
                        HostStore.savePrefs(ctx, prefs)
                    }
                    ToggleItem("Block Sensitive Clips", "Skip OTPs, passwords, keys & payment cards", prefs.blockSensitiveSync) { v ->
                        prefs = prefs.copy(blockSensitiveSync = v)
                        HostStore.savePrefs(ctx, prefs)
                    }
                    ToggleItem("Auto-Copy PC Clipboard", "Write incoming clips + show 1-tap Copy alert", prefs.autoCopyClip) { v ->
                        prefs = prefs.copy(autoCopyClip = v)
                        HostStore.savePrefs(ctx, prefs)
                    }
                    ToggleItem("Clipboard Notifications", "Notify with Copy action (masked if sensitive)", prefs.notifyClips) { v ->
                        prefs = prefs.copy(notifyClips = v)
                        HostStore.savePrefs(ctx, prefs)
                    }
                    ToggleItem("Auto-Save Incoming Files", "Save straight to Downloads/GlassBridge", prefs.autoSaveFiles) { v ->
                        prefs = prefs.copy(autoSaveFiles = v)
                        HostStore.savePrefs(ctx, prefs)
                    }
                    ToggleItem("File Received Notifications", "Show alert with 1-tap Open button", prefs.notifyFiles) { v ->
                        prefs = prefs.copy(notifyFiles = v)
                        HostStore.savePrefs(ctx, prefs)
                    }
                }
                GlassCard {
                    Text("Phone Notifications → Computer", color = Color.White, fontWeight = FontWeight.SemiBold, fontSize = 14.sp)
                    Spacer(Modifier.height(5.dp))
                    Text("Requires Notification Access permission. Messages are hidden unless you turn on previews. Use only on trusted networks.", color = Color(0xAABBC7D6), fontSize = 11.sp)
                    ToggleItem("Mirror Android Notifications", "WhatsApp, Instagram, SMS, calls and other app alerts", prefs.mirrorNotifications) { v ->
                        prefs = prefs.copy(mirrorNotifications = v)
                        HostStore.savePrefs(ctx, prefs)
                    }
                    ToggleItem("Include Message Previews", "Sends title and message text over the local network — private Wi-Fi only", prefs.notificationPreviews) { v ->
                        prefs = prefs.copy(notificationPreviews = v)
                        HostStore.savePrefs(ctx, prefs)
                    }
                    OutlinedButton(onClick = {
                        ctx.startActivity(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))
                    }, modifier = Modifier.fillMaxWidth()) { Text("Grant Notification Access") }
                    OutlinedButton(onClick = {
                        val h = active
                        if (h == null) Toast.makeText(ctx, "Pair a laptop first", Toast.LENGTH_SHORT).show()
                        else scope.launch(Dispatchers.IO) {
                            val r = BridgeApi.postJson(h, "/api/phone/notify", JSONObject()
                                .put("package", ctx.packageName).put("app", "GlassBridge")
                                .put("title", "Test notification").put("text", "Phone → laptop is working")
                                .put("preview", true).put("category", "test")
                                .put("posted_at", System.currentTimeMillis()))
                            withContext(Dispatchers.Main) {
                                Toast.makeText(ctx, if (r?.optBoolean("ok") == true) "Test sent to computer" else "Could not send test", Toast.LENGTH_SHORT).show()
                            }
                        }
                    }, modifier = Modifier.fillMaxWidth()) { Text("Send Test Notification") }
                }
                GlassCard {
                    Text("Power & Background", color = Color.White, fontWeight = FontWeight.SemiBold, fontSize = 14.sp)
                    ToggleItem("Background Instant Listener", "Keep persistent local socket while active", prefs.bgListener) { v ->
                        prefs = prefs.copy(bgListener = v)
                        HostStore.savePrefs(ctx, prefs)
                        if (v && active != null) BridgeService.start(ctx) else BridgeService.stop(ctx)
                    }
                    ToggleItem("Auto-Reconnect", "Reconnect with backoff after Wi-Fi/hotspot switch", prefs.autoReconnect) { v ->
                        prefs = prefs.copy(autoReconnect = v)
                        HostStore.savePrefs(ctx, prefs)
                    }
                    ToggleItem("Low-Power Standby", "Longer backoff intervals to reduce battery draw", prefs.lowPower) { v ->
                        prefs = prefs.copy(lowPower = v)
                        HostStore.savePrefs(ctx, prefs)
                    }
                }
                GlassCard {
                    Text("Diagnostics (V6)", color = Color.White, fontWeight = FontWeight.SemiBold, fontSize = 14.sp)
                    Spacer(Modifier.height(6.dp))
                    val latencyLabel = if (svcStatus.latencyMs >= 0) "${svcStatus.latencyMs} ms" else "—"
                    val diagText = buildString {
                        append("State: ${svcStatus.state}")
                        append("\nLatency: $latencyLabel")
                        append("\nReconnect failures: ${svcStatus.reconnectFailures}")
                        append("\nNearby found: ${discovered.size}")
                        if (svcStatus.lastError.isNotBlank()) {
                            append("\nLast note: ${svcStatus.lastError}")
                        }
                    }
                    Text(
                        text = diagText,
                        color = Color(0xAACBD5E1),
                        fontSize = 12.sp,
                        lineHeight = 18.sp
                    )
                }
            }
            Spacer(Modifier.height(10.dp))
        }

        // Bottom bar
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 16.dp, vertical = 10.dp)
                .clip(RoundedCornerShape(16.dp))
                .background(Color(0x18FFFFFF))
                .border(1.dp, Color(0x22FFFFFF), RoundedCornerShape(16.dp))
                .padding(5.dp),
            horizontalArrangement = Arrangement.spacedBy(4.dp)
        ) {
            listOf("Home", "Remote", "Devices", "Settings").forEachIndexed { idx, label ->
                Box(
                    modifier = Modifier
                        .weight(1f)
                        .clip(RoundedCornerShape(12.dp))
                        .background(if (tab == idx) Color(0x2AFFFFFF) else Color.Transparent)
                        .clickable { tab = idx }
                        .padding(vertical = 10.dp),
                    contentAlignment = Alignment.Center
                ) {
                    Text(label, color = if (tab == idx) Color.White else Color(0x99CBD5E1), fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
                }
            }
        }
    }

    // Pause / Sleep / Disconnect Dialog
    if (showPauseDialog) {
        AlertDialog(
            onDismissRequest = { showPauseDialog = false },
            title = { Text("Connection Control") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("Current state: ${svcStatus.state.name}", fontSize = 12.5.sp, color = Color(0xAACBD5E1))
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth()) {
                        OutlinedButton(onClick = { BridgeService.pause(ctx, 15); showPauseDialog = false }, modifier = Modifier.weight(1f)) { Text("15 min") }
                        OutlinedButton(onClick = { BridgeService.pause(ctx, 30); showPauseDialog = false }, modifier = Modifier.weight(1f)) { Text("30 min") }
                    }
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth()) {
                        OutlinedButton(onClick = { BridgeService.pause(ctx, 60); showPauseDialog = false }, modifier = Modifier.weight(1f)) { Text("1 hour") }
                        OutlinedButton(onClick = { BridgeService.pause(ctx, 0); showPauseDialog = false }, modifier = Modifier.weight(1f)) { Text("Until resume") }
                    }
                    Button(onClick = { BridgeService.resume(ctx); showPauseDialog = false }, enabled = active != null, modifier = Modifier.fillMaxWidth()) { Text("Connect / Resume") }
                    OutlinedButton(onClick = { BridgeService.stop(ctx); showPauseDialog = false }, modifier = Modifier.fillMaxWidth()) { Text("Disconnect Immediately", color = Color(0xFFFF6961)) }
                }
            },
            confirmButton = { TextButton(onClick = { showPauseDialog = false }) { Text("Close") } }
        )
    }

    // Incoming glassbridge://pair QR Deep Link confirmation dialog
    (incomingQr ?: scannedQr)?.let { qr ->
        val clearQr = { scannedQr = null; pairError = ""; onConsumeQr() }
        AlertDialog(
            onDismissRequest = { if(!pairingBusy) clearQr() },
            title = { Text("Pair ${qr.name}?") },
            text = {
                Text(
                    "Platform: ${qr.platform} · ${qr.profile} access\n" +
                        "Addresses: ${qr.ips.joinToString(", ")}\n" +
                        "Verify this is your computer before pairing.\n" + pairError
                )
            },
            confirmButton = {
                TextButton(enabled = !pairingBusy, onClick = {
                    pairingBusy = true
                    scope.launch(Dispatchers.IO) {
                        val route = RouteSelector.choose(qr.ips, qr.port, qr.hostId, 2100)
                        if (route == null) {
                            withContext(Dispatchers.Main) { pairingBusy=false; pairError="No verified route. Check hotspot/Wi-Fi or Tailscale and Windows firewall." }
                            return@launch
                        }
                        val chosenIp=route.ip
                        val (ok,obj)=BridgeApi.exchangePairCode(ctx,chosenIp,qr.port,qr.code,qr.hostId)
                        withContext(Dispatchers.Main) {
                            pairingBusy = false
                            if (ok && obj.optString("token").isNotBlank()) {
                                val h = SavedHost(obj.optString("host_id",qr.hostId), obj.optString("device_name",qr.name), obj.optString("platform",qr.platform), chosenIp, qr.port, obj.optString("token"), (qr.ips+jsonIps(obj)).distinct())
                                HostStore.upsertHost(ctx, h)
                                saved = HostStore.listHosts(ctx)
                                active = h
                                BridgeService.start(ctx)
                                Toast.makeText(ctx, "Paired with ${h.name}!", Toast.LENGTH_SHORT).show()
                                clearQr()
                                tab = 0
                            } else {
                                pairError=obj.optString("error","Could not pair. Refresh the desktop QR.")
                            }
                        }
                    }
                }) { Text(if (pairingBusy) "Pairing…" else "Pair Now") }
            },
            dismissButton = { TextButton(enabled=!pairingBusy,onClick=clearQr) { Text("Cancel") } }
        )
    }

    // Nearby Radar PIN dialog
    pairingTarget?.let { target ->
        AlertDialog(
            onDismissRequest = { pairingTarget = null },
            title = { Text("Pair ${target.name}") },
            text = { OutlinedTextField(value = pinText, onValueChange = { pinText = it }, label = { Text("One-time 6-digit code") }, singleLine = true) },
            confirmButton = {
                TextButton(enabled = !pairingBusy, onClick = {
                    pairingBusy = true
                    val code = pinText.trim()
                    scope.launch(Dispatchers.IO) {
                        val (ok, obj) = BridgeApi.exchangePairCode(ctx, target.ip, target.port, code, target.id)
                        withContext(Dispatchers.Main) {
                            pairingBusy = false
                            if (ok && obj.optString("token").isNotBlank()) {
                                val h = SavedHost(target.id, target.name, target.platform, target.ip, target.port, obj.optString("token"), (target.ips+jsonIps(obj)).distinct())
                                HostStore.upsertHost(ctx, h)
                                saved = HostStore.listHosts(ctx)
                                active = h
                                pairingTarget = null
                                BridgeService.start(ctx)
                                Toast.makeText(ctx, "Paired with ${h.name}!", Toast.LENGTH_SHORT).show()
                                tab = 0
                            } else {
                                Toast.makeText(ctx, obj.optString("error", "Wrong code"), Toast.LENGTH_LONG).show()
                            }
                        }
                    }
                }) { Text(if (pairingBusy) "Pairing…" else "Pair") }
            },
            dismissButton = { TextButton(onClick = { pairingTarget = null }) { Text("Cancel") } }
        )
    }
}
