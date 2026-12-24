package com.glassbridge.app

import android.app.Activity
import android.app.AlertDialog
import android.content.ClipData
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.widget.Toast

/** Native Android Sharesheet target: Gallery/Files/YouTube/browser → GlassBridge. */
class ShareActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val host = HostStore.getActiveHost(this)
        if (host == null) {
            Toast.makeText(this, "Pair a computer in GlassBridge first", Toast.LENGTH_LONG).show()
            startActivity(Intent(this, MainActivity::class.java))
            finish()
            return
        }
        val hosts=HostStore.listHosts(this)
        if(hosts.size>1){
            AlertDialog.Builder(this).setTitle("Send to computer").setItems(hosts.map{it.name}.toTypedArray()){_, index -> send(hosts[index])}.setOnCancelListener{finish()}.show()
        }else send(host)
    }

    private fun send(host:SavedHost) {
        try {
            val incoming = intent
            val action = incoming?.action
            val files = arrayListOf<Uri>()
            if (action == Intent.ACTION_SEND_MULTIPLE) {
                @Suppress("DEPRECATION")
                val uris = incoming.getParcelableArrayListExtra<Uri>(Intent.EXTRA_STREAM)
                if (uris != null) files.addAll(uris)
            } else if (action == Intent.ACTION_SEND) {
                @Suppress("DEPRECATION")
                val uri = incoming.getParcelableExtra<Uri>(Intent.EXTRA_STREAM)
                if (uri != null) files.add(uri)
            }
            if (files.isNotEmpty()) {
                val svc = Intent(this, BridgeService::class.java)
                    .setAction(BridgeService.ACTION_UPLOAD)
                    .putParcelableArrayListExtra("uris", files).putExtra("host_id",host.id)
                    .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                val clip = ClipData.newUri(contentResolver, "GlassBridge files", files.first())
                files.drop(1).forEach { clip.addItem(ClipData.Item(it)) }
                svc.clipData = clip   // Explicitly carry temporary read grants into the foreground service.
                startForegroundService(svc)
                Toast.makeText(this, "Sending ${files.size} file(s) to ${host.name}", Toast.LENGTH_SHORT).show()
            } else {
                val text = when (action) {
                    Intent.ACTION_PROCESS_TEXT -> incoming.getCharSequenceExtra(Intent.EXTRA_PROCESS_TEXT)?.toString()
                    Intent.ACTION_SEND, Intent.ACTION_SEND_MULTIPLE -> incoming.getCharSequenceExtra(Intent.EXTRA_TEXT)?.toString()
                    else -> null
                }
                if (text.isNullOrBlank()) {
                    Toast.makeText(this, "Nothing shareable was provided", Toast.LENGTH_SHORT).show()
                } else {
                    startForegroundService(
                        Intent(this, BridgeService::class.java)
                            .setAction(BridgeService.ACTION_SEND_TEXT).putExtra("text", text).putExtra("host_id",host.id).putExtra("explicit_share",true)
                    )
                    Toast.makeText(this, "Sending to ${host.name}", Toast.LENGTH_SHORT).show()
                }
            }
        } catch (e: Exception) {
            Toast.makeText(this, "Share failed: ${e.message ?: "unknown error"}", Toast.LENGTH_LONG).show()
        } finally {
            finish()
        }
    }
}
