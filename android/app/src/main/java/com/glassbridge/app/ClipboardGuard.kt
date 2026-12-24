package com.glassbridge.app

import android.content.ClipDescription
import android.os.Build
import java.security.MessageDigest
import java.util.UUID

object ClipboardGuard {
    private const val WINDOW_MS = 4500L
    private val lock = Any()
    private val seenEvents = LinkedHashMap<String, Long>()
    private var lastHash: String = ""
    private var lastTs: Long = 0L

    private val PEM_RE = Regex("""-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----""")
    private val JWT_RE = Regex("""\beyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}\b""")
    private val SECRET_RE = Regex("""\b(?:ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,})\b""")
    private val OTP_CTX_RE = Regex("""(?:\botp\b|verification code|security code|passcode|one[- ]time|2fa|mfa|login code)""", RegexOption.IGNORE_CASE)
    private val OTP_NUM_RE = Regex("^\\d{4,8}\$")
    private val OTP_EMBED_RE = Regex("""\b\d{4,8}\b""")
    private val CARD_RE = Regex("""(?<!\d)(?:\d[ -]?){13,19}(?!\d)""")
    private val PWD_RE = Regex("""^\s*(?:password|passwd|pwd|secret|api[_-]?key)\s*[:=]\s*\S+""", RegexOption.IGNORE_CASE)

    fun sha256Short(text: String): String {
        val dig = MessageDigest.getInstance("SHA-256").digest(text.toByteArray(Charsets.UTF_8))
        return dig.joinToString("") { "%02x".format(it) }.take(24)
    }

    private fun luhnOk(digits: String): Boolean {
        if (digits.length !in 13..19 || !digits.all { it.isDigit() }) return false
        var sum = 0
        val rev = digits.reversed()
        for (i in rev.indices) {
            var n = rev[i] - '0'
            if (i % 2 == 1) {
                n *= 2
                if (n > 9) n -= 9
            }
            sum += n
        }
        return sum % 10 == 0
    }

    fun isSensitive(text: String, desc: ClipDescription? = null): Boolean {
        if (desc != null && Build.VERSION.SDK_INT >= 33) {
            if (desc.extras?.getBoolean(ClipDescription.EXTRA_IS_SENSITIVE, false) == true) return true
        }
        val s = text.trim()
        if (s.isEmpty()) return false
        if (PEM_RE.containsMatchIn(s) || SECRET_RE.containsMatchIn(s) || JWT_RE.containsMatchIn(s) || PWD_RE.containsMatchIn(s)) return true
        if (OTP_NUM_RE.matches(s)) return true
        if (s.length <= 220 && OTP_CTX_RE.containsMatchIn(s) && OTP_EMBED_RE.containsMatchIn(s)) return true
        for (m in CARD_RE.findAll(s)) {
            if (luhnOk(m.value.replace(" ", "").replace("-", ""))) return true
        }
        return false
    }

    fun isDuplicate(text: String, eventId: String = ""): Boolean {
        val now = System.currentTimeMillis()
        val h = sha256Short(text)
        synchronized(lock) {
            val it = seenEvents.entries.iterator()
            while (it.hasNext()) {
                if (now - it.next().value > 60_000L) it.remove()
            }
            if (eventId.isNotBlank() && seenEvents.containsKey(eventId)) return true
            return h == lastHash && (now - lastTs) <= WINDOW_MS
        }
    }

    fun record(text: String, eventId: String = ""): String {
        val now = System.currentTimeMillis()
        val eid = eventId.ifBlank { UUID.randomUUID().toString().replace("-", "").take(16) }
        synchronized(lock) {
            seenEvents[eid] = now
            lastHash = sha256Short(text)
            lastTs = now
        }
        return eid
    }
}
