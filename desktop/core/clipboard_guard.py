"""Clipboard loop prevention, deduplication, classification, and sensitive-data detection."""

import hashlib
import re
import threading
import time
import uuid

_URL_RE = re.compile(r"^https?://\S+$", re.I)
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PEM_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}\b")
_SECRET_PREFIX_RE = re.compile(
    r"\b(?:ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,})\b"
)
_OTP_CTX_RE = re.compile(r"(?:\botp\b|verification code|security code|passcode|one[- ]time|2fa|mfa|login code)", re.I)
_OTP_NUM_RE = re.compile(r"^\d{4,8}$")
_CARD_CAND_RE = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")
_PASSWORD_LINE_RE = re.compile(r"^\s*(?:password|passwd|pwd|secret|api[_-]?key)\s*[:=]\s*\S+", re.I)


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:24]


def _luhn_ok(digits: str) -> bool:
    if not (13 <= len(digits) <= 19) or not digits.isdigit():
        return False
    total = 0
    rev = digits[::-1]
    for i, ch in enumerate(rev):
        n = ord(ch) - 48
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def detect_sensitive(text: str, flagged_by_os: bool = False) -> tuple[bool, str]:
    """Detects OTPs, passwords, private keys, API tokens, JWTs, and Luhn-valid card numbers."""
    if flagged_by_os:
        return True, "os_sensitive_flag"
    s = text.strip()
    if not s:
        return False, ""
    if _PEM_RE.search(s):
        return True, "private_key"
    if _SECRET_PREFIX_RE.search(s):
        return True, "api_token"
    if _JWT_RE.search(s):
        return True, "jwt_token"
    if _PASSWORD_LINE_RE.search(s):
        return True, "password_assignment"
    if _OTP_NUM_RE.match(s):
        return True, "otp_code"
    if len(s) <= 220 and _OTP_CTX_RE.search(s) and re.search(r"\b\d{4,8}\b", s):
        return True, "otp_message"
    for m in _CARD_CAND_RE.finditer(s):
        digits = re.sub(r"[ -]", "", m.group(0))
        if _luhn_ok(digits):
            return True, "payment_card"
    return False, ""


def classify_text(text: str) -> str:
    s = text.strip()
    if _URL_RE.match(s):
        return "link"
    if _EMAIL_RE.match(s):
        return "email"
    if "\n" in s and any(tok in s for tok in ("def ", "function ", "class ", "const ", "import ", "=>", "{", "SELECT ")):
        return "code"
    return "text"


class ClipboardLoopGuard:
    """Suppresses duplicate clipboard events & cross-device echo loops."""

    def __init__(self, window_sec: float = 4.0):
        self._lock = threading.Lock()
        self._window = window_sec
        self._seen_events: dict[str, float] = {}
        self._last_hash: str = ""
        self._last_origin: str = ""
        self._last_ts: float = 0.0

    def _prune(self, now: float) -> None:
        cutoff = now - 60.0
        self._seen_events = {k: v for k, v in self._seen_events.items() if v >= cutoff}

    def is_duplicate(self, text: str, origin_id: str = "", event_id: str = "") -> bool:
        now = time.time()
        h = content_hash(text)
        with self._lock:
            self._prune(now)
            if event_id and event_id in self._seen_events:
                return True
            if h == self._last_hash and (now - self._last_ts) <= self._window:
                return True
            return False

    def record(self, text: str, origin_id: str, event_id: str | None = None) -> tuple[str, str]:
        now = time.time()
        h = content_hash(text)
        eid = event_id or uuid.uuid4().hex[:16]
        with self._lock:
            self._prune(now)
            self._seen_events[eid] = now
            self._last_hash = h
            self._last_origin = origin_id
            self._last_ts = now
        return h, eid
