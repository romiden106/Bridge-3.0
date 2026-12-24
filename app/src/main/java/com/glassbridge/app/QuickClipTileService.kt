package com.glassbridge.app

import android.app.PendingIntent
import android.content.Intent
import android.os.Build
import android.service.quicksettings.Tile
import android.service.quicksettings.TileService

class QuickClipTileService : TileService() {
    override fun onStartListening() {
        val st = BridgeService.status.value
        val host = HostStore.getActiveHost(this)
        qsTile?.apply {
            label = if (st.state == ConnectionState.CONNECTED) "Send Clip" else "GlassBridge"
            if (Build.VERSION.SDK_INT >= 29) {
                subtitle = when {
                    host == null -> "Pair in app"
                    st.state == ConnectionState.CONNECTED -> host.name
                    st.state == ConnectionState.PAUSED -> "Paused · tap resume"
                    st.state == ConnectionState.SEARCHING -> "Searching…"
                    else -> "Disconnected"
                }
            }
            state = when (st.state) {
                ConnectionState.CONNECTED -> Tile.STATE_ACTIVE
                ConnectionState.PAUSED, ConnectionState.DISCONNECTED, ConnectionState.ERROR -> Tile.STATE_INACTIVE
                else -> Tile.STATE_INACTIVE
            }
            updateTile()
        }
    }

    override fun onClick() {
        val host = HostStore.getActiveHost(this)
        val st = BridgeService.status.value.state
        when {
            host == null -> openActivity(Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            st == ConnectionState.PAUSED -> BridgeService.resume(this)
            st == ConnectionState.DISCONNECTED -> BridgeService.start(this)
            else -> openActivity(Intent(this, QuickSyncClipActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        }
        onStartListening()
    }

    private fun openActivity(intent: Intent) {
        if (Build.VERSION.SDK_INT >= 34) {
            val pi = PendingIntent.getActivity(this, 77, intent, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
            startActivityAndCollapse(pi)
        } else {
            @Suppress("DEPRECATION")
            startActivityAndCollapse(intent)
        }
    }
}
