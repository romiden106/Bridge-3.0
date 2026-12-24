package com.glassbridge.app

import android.app.Notification
import android.app.PendingIntent
import android.app.RemoteInput
import android.content.Intent
import android.os.Bundle
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import org.json.JSONObject
import java.util.concurrent.ArrayBlockingQueue
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.ThreadPoolExecutor
import java.util.concurrent.TimeUnit

/** Mirrors notifications & executes Windows/Mac quick-reply / dismiss actions when supported by Android. */
class PhoneNotificationListener : NotificationListenerService() {
    private val executor = ThreadPoolExecutor(
        1, 1, 10, TimeUnit.SECONDS,
        ArrayBlockingQueue(60),
        ThreadPoolExecutor.DiscardOldestPolicy()
    )
    private val recent = HashMap<String, Long>()

    companion object {
        private data class ReplyTarget(val action: Notification.Action, val remoteInput: RemoteInput)
        private val replyTargets = ConcurrentHashMap<String, ReplyTarget>()
        @Volatile private var instance: PhoneNotificationListener? = null

        fun replyToNotification(key: String, replyText: String): Boolean {
            val target = replyTargets[key] ?: return false
            val ctx = instance ?: return false
            return try {
                val intent = Intent()
                val bundle = Bundle()
                bundle.putCharSequence(target.remoteInput.resultKey, replyText)
                RemoteInput.addResultsToIntent(arrayOf(target.remoteInput), intent, bundle)
                target.action.actionIntent.send(ctx, 0, intent)
                true
            } catch (_: Exception) {
                false
            }
        }

        fun dismissNotification(key: String) {
            replyTargets.remove(key)
            try {
                instance?.cancelNotification(key)
            } catch (_: Exception) {}
        }
    }

    override fun onListenerConnected() {
        super.onListenerConnected()
        instance = this
    }

    override fun onNotificationRemoved(sbn: StatusBarNotification?) {
        sbn?.key?.let { replyTargets.remove(it) }
    }

    override fun onNotificationPosted(sbn: StatusBarNotification?) {
        if (sbn == null || sbn.packageName == packageName) return
        val prefs = HostStore.getPrefs(this)
        if (!prefs.mirrorNotifications || BridgeService.status.value.state != ConnectionState.CONNECTED) return
        val host = HostStore.getActiveHost(this) ?: return
        val n = sbn.notification ?: return
        if (n.visibility == Notification.VISIBILITY_SECRET) return
        if (n.flags and Notification.FLAG_GROUP_SUMMARY != 0) return
        val excluded = prefs.blockedNotificationApps.split(',').map { it.trim() }
        if (sbn.packageName in excluded) return
        val key = sbn.key ?: return
        val now = System.currentTimeMillis()
        synchronized(recent) {
            if ((now - (recent[key] ?: 0L)) < 650L) return
            recent[key] = now
            if (recent.size > 150) {
                recent.entries.removeAll { now - it.value > 120_000L }
            }
        }

        // Detect inline RemoteInput reply capability (WhatsApp, Telegram, Instagram, SMS, Gmail, etc.)
        var canReply = false
        n.actions?.forEach { act ->
            val ri = act.remoteInputs?.firstOrNull()
            if (ri != null && act.actionIntent != null) {
                replyTargets[key] = ReplyTarget(act, ri)
                canReply = true
            }
        }

        val extras = n.extras
        val title = extras?.getCharSequence(Notification.EXTRA_TITLE)?.toString().orEmpty()
        val bigText = extras?.getCharSequence(Notification.EXTRA_BIG_TEXT)?.toString().orEmpty()
        val summary = bigText.ifBlank { extras?.getCharSequence(Notification.EXTRA_TEXT)?.toString().orEmpty() }
        val appName = try {
            packageManager.getApplicationLabel(packageManager.getApplicationInfo(sbn.packageName, 0)).toString()
        } catch (_: Exception) { sbn.packageName.substringAfterLast('.') }

        val body = JSONObject()
            .put("package", sbn.packageName.take(160))
            .put("app", appName.take(80))
            .put("key", key.take(180))
            .put("category", (n.category ?: "").take(40))
            .put("title", if (prefs.notificationPreviews) title.take(160) else "")
            .put("text", if (prefs.notificationPreviews) summary.take(400) else "")
            .put("preview", prefs.notificationPreviews)
            .put("can_reply", canReply)
            .put("posted_at", sbn.postTime)
            .put("event_id", "${sbn.packageName}:${sbn.id}:${sbn.postTime}")
        executor.execute {
            try { BridgeApi.postJson(host, "/api/phone/notify", body) } catch (_: Exception) {}
        }
    }

    override fun onDestroy() {
        if (instance === this) instance = null
        executor.shutdownNow()
        super.onDestroy()
    }
}
