package com.glassbridge.app

import android.app.Activity
import android.content.ClipboardManager
import android.content.Context
import android.os.Bundle
import android.widget.Toast
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

class QuickSyncClipActivity : Activity() {
    private var handled = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (!hasFocus || handled) return
        handled = true
        val host = HostStore.getActiveHost(this)
        if (host == null) {
            Toast.makeText(this, "Pair a computer in GlassBridge first", Toast.LENGTH_SHORT).show()
            finish()
            return
        }
        val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
        val clip = cm.primaryClip
        val text = clip?.takeIf { it.itemCount > 0 }?.getItemAt(0)?.coerceToText(this)?.toString().orEmpty()
        if (text.isBlank()) {
            Toast.makeText(this, "Phone clipboard is empty", Toast.LENGTH_SHORT).show()
            finish()
            return
        }
        val sensitive = ClipboardGuard.isSensitive(text, clip?.description)
        CoroutineScope(Dispatchers.IO).launch {
            val (ok, reason) = BridgeApi.pushClipboard(applicationContext, host, text, sensitive, auto = false, force = true)
            withContext(Dispatchers.Main) {
                val msg = when {
                    ok && reason == "opened" -> "Opened link on ${host.name}"
                    ok -> "Clipboard sent to ${host.name}"
                    reason == "paused" -> "Clipboard sync paused on ${host.name}"
                    reason == "denied" -> "Clipboard permission disabled on ${host.name}"
                    else -> "Could not reach ${host.name}"
                }
                Toast.makeText(applicationContext, msg, Toast.LENGTH_SHORT).show()
            }
        }
        finish()
    }
}
