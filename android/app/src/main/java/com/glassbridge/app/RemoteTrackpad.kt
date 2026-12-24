package com.glassbridge.app

import android.os.SystemClock
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Slider
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.channels.BufferOverflow
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.launch
import org.json.JSONObject
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import kotlin.math.abs

/**
 * Ultra-low-latency remote input sender (GlassBridge V5).
 * Sends cursor move/scroll deltas over authenticated UDP (port+1) for instant 120Hz tracking,
 * with reliable HTTP fallback for clicks, keyboard text, and presentation keys.
 * Works on both Windows 11 and macOS with zero ADB dependency.
 */
private class RemoteInputSender(private val host: SavedHost) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val udpQueue = Channel<JSONObject>(capacity = 24, onBufferOverflow = BufferOverflow.DROP_OLDEST)
    private val httpQueue = Channel<JSONObject>(capacity = 12, onBufferOverflow = BufferOverflow.DROP_OLDEST)

    init {
        scope.launch {
            val sock = try { DatagramSocket() } catch (_: Exception) { null }
            val udpPort = host.port + 1
            try {
                for (cmd in udpQueue) {
                    val ip = RouteSelector.route(host)
                    var sentUdp = false
                    if (sock != null && !RouteSelector.internet(ip)) {
                        try {
                            val pktObj = JSONObject(cmd.toString()).put("token", host.token)
                            val bytes = pktObj.toString().toByteArray(Charsets.UTF_8)
                            sock.send(DatagramPacket(bytes, bytes.size, InetAddress.getByName(ip), udpPort))
                            sentUdp = true
                        } catch (_: Exception) {}
                    }
                    if (!sentUdp) {
                        try { BridgeApi.postJson(host, "/api/touchpad", cmd) } catch (_: Exception) {}
                    }
                }
            } finally {
                sock?.close()
            }
        }
        scope.launch {
            for (cmd in httpQueue) {
                try { BridgeApi.postJson(host, "/api/touchpad", cmd) } catch (_: Exception) {}
            }
        }
    }

    fun move(dx: Float, dy: Float, sens: Float) {
        if (abs(dx) < 0.05f && abs(dy) < 0.05f) return
        udpQueue.trySend(JSONObject().put("type", "move").put("dx", dx).put("dy", dy).put("sensitivity", sens))
    }

    fun scroll(amount: Float) {
        if (abs(amount) < 0.01f) return
        udpQueue.trySend(JSONObject().put("type", "scroll").put("dy", amount))
    }

    fun click(button: String = "left") {
        httpQueue.trySend(JSONObject().put("type", "click").put("button", button))
    }

    fun doubleClick() {
        httpQueue.trySend(JSONObject().put("type", "double_click"))
    }

    fun drag(start: Boolean) {
        httpQueue.trySend(JSONObject().put("type", if (start) "drag_start" else "drag_end"))
    }

    fun key(name: String) {
        httpQueue.trySend(JSONObject().put("type", "key").put("key", name))
    }

    fun typeText(text: String) {
        if (text.isNotBlank()) httpQueue.trySend(JSONObject().put("type", "type").put("text", text.take(2000)))
    }

    fun close() {
        udpQueue.close()
        httpQueue.close()
        scope.cancel()
    }
}

@Composable
fun RemoteTrackpad(host: SavedHost?) {
    val sender = remember(host?.id, host?.ip, host?.port, host?.token) {
        host?.let { RemoteInputSender(it) }
    }
    DisposableEffect(sender) { onDispose { sender?.close() } }
    var sensitivity by remember { mutableFloatStateOf(1.35f) }
    var dragLocked by remember { mutableStateOf(false) }
    var textInput by remember { mutableStateOf("") }
    var lastTapMs by remember { mutableLongStateOf(0L) }
    val available = sender != null

    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Text("Liquid Glass Trackpad & Remote", color = Color.White, fontWeight = FontWeight.Bold, fontSize = 19.sp)
        Text(
            if (host == null) "Pair your laptop or Mac in Devices first."
            else "Controlling ${host.name} (${host.platform}) · 120Hz UDP + HTTP · zero ADB",
            color = Color(0xFF9DB1C9), fontSize = 12.sp
        )

        Box(
            modifier = Modifier
                .fillMaxWidth()
                .height(330.dp)
                .background(
                    Brush.linearGradient(listOf(Color(0x331E2942), Color(0x2238BDF8), Color(0x33241B35))),
                    RoundedCornerShape(24.dp)
                )
                .border(1.2.dp, Color(0x557CE8FF), RoundedCornerShape(24.dp))
                .pointerInput(sender, available, sensitivity) {
                    if (!available || sender == null) return@pointerInput
                    awaitEachGesture {
                        val down = awaitFirstDown(requireUnconsumed = false)
                        val started = SystemClock.uptimeMillis()
                        var lastOne = down.position
                        var previousTwoY: Float? = null
                        var oneMoved = 0f
                        var twoMoved = 0f
                        var twoFingers = false
                        var lastSent = 0L
                        var accX = 0f
                        var accY = 0f
                        var accScroll = 0f
                        while (true) {
                            val event = awaitPointerEvent()
                            val pressed = event.changes.filter { it.pressed }
                            if (pressed.isEmpty()) break
                            if (pressed.size >= 2) {
                                twoFingers = true
                                val currentY = (pressed[0].position.y + pressed[1].position.y) / 2f
                                val prev = previousTwoY
                                if (prev != null) {
                                    val deltaY = currentY - prev
                                    twoMoved += abs(deltaY)
                                    accScroll += -deltaY / 28f
                                }
                                previousTwoY = currentY
                            } else if (!twoFingers) {
                                val p = pressed[0].position
                                val delta = p - lastOne
                                lastOne = p
                                oneMoved += delta.getDistance()
                                accX += delta.x
                                accY += delta.y
                            }
                            val now = SystemClock.uptimeMillis()
                            if (now - lastSent >= 10L) {
                                if (abs(accX) + abs(accY) > 0.3f) {
                                    sender.move(accX, accY, sensitivity)
                                    accX = 0f; accY = 0f
                                }
                                if (abs(accScroll) > 0.05f) {
                                    sender.scroll(accScroll)
                                    accScroll = 0f
                                }
                                lastSent = now
                            }
                            event.changes.forEach { it.consume() }
                        }
                        if (abs(accX) + abs(accY) > 0.3f) sender.move(accX, accY, sensitivity)
                        if (abs(accScroll) > 0.05f) sender.scroll(accScroll)
                        val duration = SystemClock.uptimeMillis() - started
                        if (duration < 320L) {
                            if (twoFingers && twoMoved < 14f) {
                                sender.click("right")
                            } else if (!twoFingers && oneMoved < 14f) {
                                val nowTap = SystemClock.uptimeMillis()
                                if (nowTap - lastTapMs < 260L) {
                                    sender.doubleClick()
                                    lastTapMs = 0L
                                } else {
                                    sender.click("left")
                                    lastTapMs = nowTap
                                }
                            }
                        }
                    }
                },
            contentAlignment = Alignment.Center
        ) {
            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                Text("🫧 GLASS TOUCH SURFACE", color = Color(0xFF95E6FF), fontWeight = FontWeight.Bold, fontSize = 14.sp)
                Spacer(Modifier.height(6.dp))
                Text("1-finger slide = cursor · Tap = click · Double-tap = double-click", color = Color(0xCCD5E5F7), fontSize = 11.5.sp)
                Text("2-finger slide = scroll · 2-finger tap = right-click", color = Color(0x99B2C3D7), fontSize = 11.sp)
            }
        }

        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedButton(onClick = { sender?.click("left") }, enabled = available, modifier = Modifier.weight(1f)) {
                Text("Left Click", fontSize = 12.sp)
            }
            OutlinedButton(
                onClick = {
                    dragLocked = !dragLocked
                    sender?.drag(dragLocked)
                },
                enabled = available,
                modifier = Modifier.weight(1f)
            ) {
                Text(if (dragLocked) "Release Drag" else "Drag Hold", fontSize = 12.sp)
            }
            OutlinedButton(onClick = { sender?.click("right") }, enabled = available, modifier = Modifier.weight(1f)) {
                Text("Right Click", fontSize = 12.sp)
            }
        }

        Text("Sensitivity: ${"%.2f".format(sensitivity)}x", color = Color(0xFFB8C7DA), fontSize = 12.sp)
        Slider(value = sensitivity, onValueChange = { sensitivity = it }, valueRange = 0.5f..3.0f, enabled = available)

        OutlinedTextField(
            value = textInput,
            onValueChange = { textInput = it },
            placeholder = { Text("Type text straight onto computer…") },
            enabled = available,
            modifier = Modifier.fillMaxWidth(),
            singleLine = false,
            maxLines = 3
        )
        Button(
            onClick = { sender?.typeText(textInput); textInput = "" },
            enabled = available && textInput.isNotBlank(),
            modifier = Modifier.fillMaxWidth()
        ) { Text("Send Keyboard Text") }

        Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
            listOf("esc" to "Esc", "tab" to "Tab", "enter" to "Enter", "backspace" to "Del", "f5" to "Present").forEach { (key, label) ->
                OutlinedButton(onClick = { sender?.key(key) }, enabled = available, modifier = Modifier.weight(1f), contentPadding = PaddingValues(horizontal = 3.dp)) {
                    Text(label, fontSize = 11.sp)
                }
            }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(5.dp)) {
            listOf("left" to "←", "up" to "↑", "down" to "↓", "right" to "→", "pageup" to "PgUp", "pagedown" to "PgDn").forEach { (key, label) ->
                OutlinedButton(onClick = { sender?.key(key) }, enabled = available, modifier = Modifier.weight(1f), contentPadding = PaddingValues(horizontal = 2.dp)) {
                    Text(label, fontSize = 12.sp)
                }
            }
        }
    }
}
