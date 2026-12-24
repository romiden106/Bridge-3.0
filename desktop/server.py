#!/usr/bin/env python3
"""
GlassBridge V6 — Modular Cross-Device Bridge Server (Windows 11 + macOS)
Upgrades v2 in-place with:
  - Per-device authenticated tokens (salted SHA-256) + expiring one-time 6-digit pairing codes
  - glassbridge://pair native QR deep-link payloads (no long-lived token in URLs)
  - Hotspot-resilient multi-interface discovery (directed subnet broadcast + gateway unicast)
  - Authoritative connection state machine (CONNECTED/SEARCHING/PAUSED/SLEEPING/DISCONNECTED/ERROR)
    with timed pauses (15m / 30m / 1h / indefinite) & independent channel gates
  - Real loop-prevented, deduplicated two-way clipboard with sensitive-data exclusion
  - Native in-process Win32 Shell_NotifyIconW system tray + single-instance mutex
  - Optional native macOS NSStatusBar companion (core/mac_menubar.py)
  - Automatic migration of existing v2 config.json & vault.json
Zero required third-party Python packages (Python 3.9+ stdlib only).
"""

import ctypes
import ctypes.wintypes
import json
import ipaddress
import mimetypes
import os
import queue
import re
import shlex
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from collections import deque
from pathlib import Path

VERSION = "6.0.0"
FROZEN = bool(getattr(sys, "frozen", False))
BASE_DIR = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent
RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR))
UI_DIR = RESOURCE_DIR / "ui"
LOG_DIR = BASE_DIR / "logs"
LOG_PATH = LOG_DIR / "glassbridge.log"
CONFIG_PATH = BASE_DIR / "config.json"
DEVICES_PATH = BASE_DIR / "devices.json"
VAULT_PATH = BASE_DIR / "vault.json"
PID_PATH = BASE_DIR / "glassbridge.pid"

# Phone notifications are kept only in memory; restart clears them.
SHELL_OPEN = None


  # native desktop shell callback
SHELL_QUIT = None
DOCK_REF = []  # Optional Windows hover dock child process
PHONE_NOTIFICATIONS = deque(maxlen=80)
PHONE_NOTIFICATIONS_LOCK = threading.Lock()

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

sys.path.insert(0, str(BASE_DIR))
from core import network as NET
from core.routes import TransferLedger
from core import qr_gen  # noqa: E402
from core.clipboard_guard import ClipboardLoopGuard, classify_text, content_hash, detect_sensitive  # noqa: E402
from core.connection import ConnectionManager  # noqa: E402
from core.discovery import DISCOVERY_PORT, enumerate_interfaces, run_discovery_loop  # noqa: E402
from core.mac_menubar import launch_menubar_blocking, set_launch_at_login  # noqa: E402
from core.security import SecurityManager
from core.input_engine import NativeInputEngine, UdpInputServer
from core.win_toast import extract_otp, send_native_toast
from core.tunnel import QuickTunnelManager, detect_tailscale
from core.sys_controls import SystemController
from core.win_glass import apply_window_glass, resize_window
  # noqa: E402
from core.win_tray import WindowsTray, acquire_single_instance  # noqa: E402

SHELL_GLASS = None

SHELL_ISLAND = None
SHELL_DOCK = None
SHELL_RESIZE = None
SYS_CTRL = SystemController(BASE_DIR)
PHONE_TELEMETRY: dict[str, dict] = {}
PHONE_TELEMETRY_LOCK = threading.Lock()

INPUT_ENGINE = NativeInputEngine(enabled_fn=lambda: bool(CONFIG.get("remote_input_enabled", True)) and CONN.is_accepting_traffic())
UDP_INPUT = None
TUNNEL_MGR = None


WINDOW_SIZES = {
    "mini": (440, 112),
    "small": (440, 680),
    "compact": (440, 680),
    "medium": (1080, 700),
    "large": (1320, 840),
    "full": (1320, 840),
}
THEMES = ("obsidian", "tahoe", "arctic", "oled", "twilight", "sage", "espresso", "nordic")
ACCENTS = {
    "blue": "#0A84FF",
    "ice": "#38bdf8",
    "silver": "#e2e8f0",
    "emerald": "#34d399",
    "violet": "#a78bfa",
    "coral": "#fb7185",
    "amber": "#fbbf24",
}

_LOG_LOCK = threading.Lock()


def log(msg: str) -> None:
    """Writes non-sensitive lifecycle/diagnostic lines to logs/glassbridge.log (max ~256 KB)."""
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with _LOG_LOCK:
            if LOG_PATH.exists() and LOG_PATH.stat().st_size > 262_144:
                old = LOG_PATH.with_suffix(".old.log")
                LOG_PATH.replace(old)
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(f"[{stamp}] {msg}\n")
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Configuration & v2 -> v3 In-Place Migration
# ---------------------------------------------------------------------------
def _startup_link_path() -> Path:
    return Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "GlassBridge.lnk"


def load_config() -> tuple[dict, str]:
    defaults = {
        "schema_version": 3,
        "host_id": uuid.uuid4().hex[:12],
        "port": 8765,
        "device_name": socket.gethostname(),
        "preferred_ip": "",
        "phone_ip": "",
        "phone_port": 5555,
        "adb_connection_mode": "tls",
        "drop_dir": str(BASE_DIR / "Drops"),
        "theme": "obsidian",
        "accent": "blue",
        "glass_blur": 28,
        "window_size": "medium",
    "glass_mode": "acrylic",
    "glass_opacity": 0.86,
    "glass_blur": 24,
    "iridescent_rim": True,
    "theme_preset": "iridescent_dark",
    "otp_forwarding": False,
    "notification_bubble": True,
    "notification_silent": False,
    "notification_privacy": False,
    "low_power": False,
    "dock_enabled": True,
    "island_enabled": True,
    "island_position": "top_center",
    "otp_auto_copy": False,
    "glass_radius": 20,
    "glass_tint": 0.42,
    "dock_position": "right",

    "dock_side": "right",
    "dock_hover_ms": 140,
    "dock_hide_ms": 900,
    "dock_scale": 1.0,
    "input_udp_port": 8766,

        # Feature toggles
        "auto_clip_sync": True,
        "block_sensitive_sync": True,   # If True, sensitive clips don't even transit; always excluded from vault!
        "auto_adb_push": False,
        "send_target": "",
        "internet_mode": True,
        "desktop_profile": "personal",
        "adb_notify_phone": True,
        "auto_open_links": False,
        "auto_reveal_files": False,
        "tray_notifications": True,
        "sound_effects": True,
        "lan_discovery": True,
        "global_hotkeys": True,
        "start_with_windows": False,
        "persist_clipboard": True,
        "auto_adb_reconnect": False,
        "allow_legacy_v2_token": False,
        "legacy_token": "",
        "remote_input_enabled": True,
        "custom_apps": [
            {"name": "WhatsApp", "pkg": "com.whatsapp"},
            {"name": "Instagram", "pkg": "com.instagram.android"},
            {"name": "Telegram", "pkg": "org.telegram.messenger"},
            {"name": "Gallery", "pkg": "com.coloros.gallery3d"},
            {"name": "Camera", "pkg": "com.oplus.camera"},
            {"name": "Files", "pkg": "com.coloros.filemanager"},
        ],
    }
    legacy_tok = ""
    if CONFIG_PATH.exists():
        try:
            saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            prev_ver = int(saved.get("schema_version", 2))
            for k in defaults:
                if k in saved:
                    defaults[k] = saved[k]
            if prev_ver < 3 and saved.get("token"):
                legacy_tok = str(saved["token"]).strip()
                defaults["legacy_token"] = legacy_tok
                defaults["allow_legacy_v2_token"] = True
                log("Migrated v2 config.json -> v3 (preserved settings & drop_dir).")
            else:
                legacy_tok = str(defaults.get("legacy_token", "")).strip()
            defaults["schema_version"] = 3
        except Exception as e:
            log(f"Config load warning (using defaults): {e}")
    if IS_WIN:
        defaults["start_with_windows"] = _startup_link_path().exists()
    save_config(defaults)
    return defaults, legacy_tok


def save_config(cfg: dict) -> None:
    try:
        tmp = CONFIG_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        tmp.replace(CONFIG_PATH)
    except Exception:
        pass


CONFIG, _LEGACY_TOKEN = load_config()
CONFIG_LOCK = threading.Lock()
CLIP_LOCK = threading.Lock()
STATE_LOCK = threading.Lock()
SSE_LOCK = threading.Lock()

MAX_HISTORY = 60
CLIP_HISTORY: list[dict] = []
SSE_CLIENTS: list[dict] = []
SERVER_REF: list[ThreadingHTTPServer] = []
TRAY_REF: list[WindowsTray] = []
STOP_EVENT = threading.Event()
START_TIME = time.time()
STATS = {"sent_files": 0, "recv_files": 0, "sent_bytes": 0, "recv_bytes": 0, "clips_synced": 0, "sensitive_skipped_vault": 0}

LEDGER = TransferLedger(BASE_DIR / "transfers.sqlite3")
FILE_LOCK = threading.RLock()
SECURITY = SecurityManager(DEVICES_PATH, legacy_token=_LEGACY_TOKEN if CONFIG.get("allow_legacy_v2_token") else "")
CLIP_GUARD = ClipboardLoopGuard(window_sec=4.0)


def _disconnect_remote_peers() -> None:
    with SSE_LOCK:
        for c in list(SSE_CLIENTS):
            if c["remote"]:
                try:
                    c["q"].put_nowait(None)  # sentinel forces SSE stream to close cleanly
                except queue.Full:
                    pass
    if _ADB_CACHED_CONNECTED or _MIRROR_PROCESS is not None:
        threading.Thread(target=adb_disconnect, kwargs={"manual": False}, daemon=True).start()


def _on_conn_change(snap: dict) -> None:
    broadcast("state", snap, local_only=False)
    if TRAY_REF:
        TRAY_REF[0].update_tooltip()


CONN = ConnectionManager(on_change=_on_conn_change, on_disconnect_peers=_disconnect_remote_peers)


def load_vault() -> None:
    if not CONFIG.get("persist_clipboard", True) or not VAULT_PATH.exists():
        return
    try:
        raw = json.loads(VAULT_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            clean = []
            for x in raw[: MAX_HISTORY + 40]:
                if isinstance(x, dict) and x.get("text") and not x.get("sensitive"):
                    is_sens, _ = detect_sensitive(str(x["text"]))
                    if not is_sens:
                        x.setdefault("favorite", False)
                        x.setdefault("pinned", False)
                        clean.append(x)
            with STATE_LOCK:
                CLIP_HISTORY[:] = clean
    except Exception:
        pass


def save_vault() -> None:
    try:
        with STATE_LOCK:
            eligible = [x for x in CLIP_HISTORY if not x.get("sensitive")]
            if not CONFIG.get("persist_clipboard", True):
                eligible = [x for x in eligible if x.get("pinned") or x.get("favorite")]
        tmp = VAULT_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(eligible, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(VAULT_PATH)
    except Exception:
        pass


def get_dirs() -> tuple[Path, Path]:
    with CONFIG_LOCK:
        root = Path(CONFIG["drop_dir"]).expanduser()
    from_p, to_p = root / "FromPhone", root / "ToPhone"
    from_p.mkdir(parents=True, exist_ok=True)
    to_p.mkdir(parents=True, exist_ok=True)
    return from_p, to_p


def broadcast(event: str, data: dict, local_only: bool = False, exclude_device_id: str = "", require_perm: str = "", target_ids=None) -> None:
    payload = f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
    targets = set(target_ids) if target_ids is not None else None
    with SSE_LOCK:
        for c in list(SSE_CLIENTS):
            if c["remote"]:
                if local_only or (targets is not None and c.get("device_id") not in targets):
                    continue
                if require_perm and not c.get("permissions", {}).get(require_perm, False):
                    continue
                if c.get("expires_at") and c["expires_at"] <= time.time():
                    continue
            if exclude_device_id and c.get("device_id") == exclude_device_id:
                continue
            try:
                c["q"].put_nowait(payload)
            except queue.Full:
                # Force a fresh connection rather than silently dropping queued deliveries.
                while True:
                    try: c["q"].get_nowait()
                    except queue.Empty: break
                try: c["q"].put_nowait(None)
                except queue.Full: pass


def resolve_targets(requested=None, perm="files"):
    """No surprise broadcasts: one eligible phone or explicit selected recipient(s)."""
    devices = [d for d in SECURITY.list_devices() if d["permissions"].get(perm)]
    ids = [d["device_id"] for d in devices]
    selected = (requested if requested is not None else CONFIG.get("send_target", "")).strip()
    if selected == "all": return ids
    if selected: return [selected] if selected in ids else []
    return ids if len(ids) == 1 else []


def publish_outgoing(fp: Path, targets=None):
    targets = resolve_targets() if targets is None else targets
    if not targets:
        return None
    tid = LEDGER.record("to_phone", fp.name, CONFIG["host_id"], fp.stat().st_size, targets)
    item = LEDGER.lookup("to_phone", fp.name)
    event = LEDGER.event(item)
    event["size_fmt"] = human_size(item["size"])
    event["stats"] = dict(STATS)
    if CONN.allow_transfers():
        broadcast("files", event, require_perm="files", target_ids=targets)
    return tid


def assign_existing(fp, targets):
    if not targets:return None
    return publish_outgoing(fp, targets)


def connected_phones() -> list[dict]:
    seen = {}
    with SSE_LOCK:
        for c in SSE_CLIENTS:
            if c["remote"]:
                key = c.get("device_id") or c["ip"]
                seen[key] = {
                    "device_id": c.get("device_id", ""),
                    "name": c["name"],
                    "ip": c["ip"],
                    "kind": c["kind"],
                    "since": int(c["since"]),
                    "route": "Internet (Tailscale)" if NET.tail_ip(c["ip"]) else "Local",
                }
    return list(seen.values())


def get_lan_ips() -> list[str]:
    ips, _ = NET.candidates(CONFIG.get("internet_mode", True))
    return ips or ["127.0.0.1"]


def active_ip() -> str:
    ips = get_lan_ips()
    pref = CONFIG.get("preferred_ip", "").strip()
    return pref if pref in ips else ips[0]


def build_pair_uri() -> str:
    pc = SECURITY.get_pair_code()
    ips = get_lan_ips()[:4]
    ip = active_ip()
    # Keep within the built-in QR encoder capacity. Host identity verified by Android.
    params = urllib.parse.urlencode({
        "v": "4", "id": CONFIG["host_id"],
        "name": re.sub(r"[^A-Za-z0-9 _.-]", "", CONFIG["device_name"])[:24] or "GlassBridge",
        "os": "windows" if IS_WIN else ("macos" if IS_MAC else sys.platform),
        "ip": ip, "ips": ",".join(ips), "port": str(CONFIG["port"]),
        "code": pc["code"], "profile": pc.get("profile", "studio"),
    })
    return f"glassbridge://pair?{params}"


def add_history(
    text: str,
    source: str = "pc",
    origin_id: str = "",
    auto: bool = False,
    sensitive: bool = False,
    sensitive_reason: str = "",
    event_id: str | None = None,
) -> dict:
    h, eid = CLIP_GUARD.record(text, origin_id or CONFIG["host_id"], event_id=event_id)
    entry = {
        "id": f"{int(time.time() * 1000)}-{uuid.uuid4().hex[:4]}",
        "event_id": eid,
        "hash": h,
        "origin_id": origin_id or CONFIG["host_id"],
        "text": text,
        "source": source,
        "kind": classify_text(text),
        "auto": auto,
        "sensitive": sensitive,
        "sensitive_reason": sensitive_reason,
        "ts": time.strftime("%H:%M"),
        "date": time.strftime("%b %d"),
        "pinned": False,
        "favorite": False,
    }
    recipients = resolve_targets(perm="clipboard") if source == "pc" else []
    entry["target_ids"] = recipients
    if sensitive:
        with STATE_LOCK:
            STATS["sensitive_skipped_vault"] += 1
            STATS["clips_synced"] += 1
        # NEVER stored in permanent history or vault.json!
        broadcast("clipboard", entry, local_only=(source=="phone" or sensitive), require_perm="clipboard", target_ids=recipients)
        return entry

    with STATE_LOCK:
        existing = next((x for x in CLIP_HISTORY if x.get("text") == text and (x.get("pinned") or x.get("favorite"))), None)
        if existing:
            existing["ts"] = entry["ts"]
            existing["event_id"] = eid
            existing["hash"] = h
            existing["origin_id"] = entry["origin_id"]
            existing["target_ids"] = recipients
            existing["source"] = source
            entry = dict(existing)
        else:
            CLIP_HISTORY[:] = [x for x in CLIP_HISTORY if not (x.get("text") == text and not x.get("pinned") and not x.get("favorite"))]
            CLIP_HISTORY.insert(0, entry)
            kept = [x for x in CLIP_HISTORY if x.get("pinned") or x.get("favorite")]
            rest = [x for x in CLIP_HISTORY if not (x.get("pinned") or x.get("favorite"))][:MAX_HISTORY]
            CLIP_HISTORY[:] = kept + rest
        STATS["clips_synced"] += 1
    save_vault()
    broadcast("clipboard", entry, local_only=(source=="phone"), require_perm="clipboard", target_ids=recipients)
    return entry


# ---------------------------------------------------------------------------
# Cross-Platform System Clipboard
# ---------------------------------------------------------------------------
def get_system_clipboard() -> str:
    with CLIP_LOCK:
        if IS_WIN:
            try:
                u, k = ctypes.windll.user32, ctypes.windll.kernel32
                u.OpenClipboard.argtypes = [ctypes.c_void_p]
                u.OpenClipboard.restype = ctypes.c_int
                u.IsClipboardFormatAvailable.argtypes = [ctypes.c_uint]
                u.GetClipboardData.argtypes = [ctypes.c_uint]
                u.GetClipboardData.restype = ctypes.c_void_p
                k.GlobalLock.argtypes = [ctypes.c_void_p]
                k.GlobalLock.restype = ctypes.c_void_p
                k.GlobalUnlock.argtypes = [ctypes.c_void_p]
                for _ in range(5):
                    if u.OpenClipboard(None):
                        break
                    time.sleep(0.015)
                else:
                    return ""
                try:
                    if not u.IsClipboardFormatAvailable(13):
                        return ""
                    h = u.GetClipboardData(13)
                    if not h:
                        return ""
                    ptr = k.GlobalLock(h)
                    if not ptr:
                        return ""
                    try:
                        return ctypes.wstring_at(ptr)
                    finally:
                        k.GlobalUnlock(h)
                finally:
                    u.CloseClipboard()
            except Exception:
                return ""
        elif IS_MAC:
            try:
                return subprocess.check_output(["pbpaste"], timeout=2).decode("utf-8", "ignore")
            except Exception:
                return ""
        return ""


def _mac_pasteboard_count() -> int:
    try:
        out = subprocess.check_output(
            ["osascript", "-l", "JavaScript", "-e", 'ObjC.import("AppKit"); $.NSPasteboard.generalPasteboard.changeCount;'],
            timeout=1.5,
        ).decode().strip()
        return int(out)
    except Exception:
        return -1


def set_system_clipboard(text: str, origin_id: str = "", event_id: str | None = None) -> bool:
    CLIP_GUARD.record(text, origin_id or CONFIG["host_id"], event_id=event_id)
    with CLIP_LOCK:
        if IS_WIN:
            try:
                u, k = ctypes.windll.user32, ctypes.windll.kernel32
                u.OpenClipboard.argtypes = [ctypes.c_void_p]
                u.OpenClipboard.restype = ctypes.c_int
                u.EmptyClipboard.argtypes = []
                u.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
                u.SetClipboardData.restype = ctypes.c_void_p
                k.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
                k.GlobalAlloc.restype = ctypes.c_void_p
                k.GlobalLock.argtypes = [ctypes.c_void_p]
                k.GlobalLock.restype = ctypes.c_void_p
                k.GlobalUnlock.argtypes = [ctypes.c_void_p]
                k.GlobalFree.argtypes = [ctypes.c_void_p]
                raw = text.encode("utf-16-le") + b"\x00\x00"
                for _ in range(5):
                    if u.OpenClipboard(None):
                        break
                    time.sleep(0.015)
                else:
                    return False
                try:
                    u.EmptyClipboard()
                    hm = k.GlobalAlloc(0x0002, len(raw))
                    if not hm:
                        return False
                    ptr = k.GlobalLock(hm)
                    if not ptr:
                        k.GlobalFree(hm)
                        return False
                    ctypes.memmove(ptr, raw, len(raw))
                    k.GlobalUnlock(hm)
                    if not u.SetClipboardData(13, hm):
                        k.GlobalFree(hm)
                        return False
                    return True
                finally:
                    u.CloseClipboard()
            except Exception:
                return False
        elif IS_MAC:
            try:
                subprocess.run(["pbcopy"], input=text.encode("utf-8"), timeout=2, check=False)
                return True
            except Exception:
                return False
        return False


def _push_clip_to_adb_async(text: str, open_link: bool = False) -> None:
    threading.Thread(target=adb_push_clipboard, args=(text, open_link), daemon=True).start()


def clipboard_watcher_loop() -> None:
    last_seq = ctypes.windll.user32.GetClipboardSequenceNumber() if IS_WIN else (_mac_pasteboard_count() if IS_MAC else -1)
    init = get_system_clipboard()
    if init:
        CLIP_GUARD.record(init, CONFIG["host_id"])
    while not STOP_EVENT.is_set():
        snap = CONN.snapshot()
        interval = 1.5 if snap["low_power"] else (0.45 if IS_WIN else 1.1)
        time.sleep(interval)
        if not CONFIG.get("auto_clip_sync", True) or not CONN.allow_clipboard():
            if IS_WIN:
                last_seq = ctypes.windll.user32.GetClipboardSequenceNumber()
            continue
        if IS_WIN:
            seq = ctypes.windll.user32.GetClipboardSequenceNumber()
            if seq == last_seq:
                continue
            last_seq = seq
        elif IS_MAC:
            seq = _mac_pasteboard_count()
            if seq >= 0 and seq == last_seq:
                continue
            last_seq = seq
        else:
            continue

        text = get_system_clipboard()
        if not text or not text.strip() or len(text) > 16000:
            continue
        if CLIP_GUARD.is_duplicate(text, CONFIG["host_id"]):
            continue
        is_sens, reason = detect_sensitive(text)
        if is_sens and CONFIG.get("block_sensitive_sync", False):
            CLIP_GUARD.record(text, CONFIG["host_id"])
            with STATE_LOCK:
                STATS["sensitive_skipped_vault"] += 1
            log(f"Blocked sensitive clipboard item from auto-sync ({reason}).")
            continue
        add_history(text, source="pc", origin_id=CONFIG["host_id"], auto=True, sensitive=is_sens, sensitive_reason=reason)
        # V4 routes normal clipboard to selected bridge recipient only.


# ---------------------------------------------------------------------------
# Desktop Window, Tray Notifications, File/Folder Pickers & Hotkeys
# ---------------------------------------------------------------------------
def notify_desktop(title: str, message: str, *, otp: str = "", can_reply: bool = False, app_name: str = "") -> None:
    if not CONFIG.get("tray_notifications", True) or not CONN.allow_notifications():
        return
    silent = bool(CONFIG.get("notification_silent", False))
    icon = UI_DIR / "icons" / "icon-192.png"
    send_native_toast(
        app_name or title,
        title,
        message,
        otp=otp,
        can_reply=can_reply,
        silent=silent,
        icon_path=icon if icon.exists() else None,
        port=int(CONFIG.get("port", 8765)),
    )
    if IS_WIN and TRAY_REF and not silent:
        try:
            TRAY_REF[0].notify(title, message)
        except Exception:
            pass


def open_desktop_window(size_key: str | None = None, view: str | None = None) -> None:
    if SHELL_OPEN:
        SHELL_OPEN(size_key,view)
        return
    key = size_key or CONFIG.get("window_size", "medium")
    w, h = WINDOW_SIZES.get(key, (1020, 680))
    qp = f"size={key}" + (f"&view={urllib.parse.quote(view)}" if view else "")
    url = f"http://127.0.0.1:{CONFIG['port']}/?{qp}"
    if IS_WIN:
        profile = os.path.join(os.environ.get("LOCALAPPDATA", ""), "GlassBridgeV6Profile")
        candidates = [
            os.path.join(os.environ.get("ProgramFiles(x86)", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
            os.path.join(os.environ.get("ProgramFiles", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
            os.path.join(os.environ.get("ProgramFiles", ""), "BraveSoftware", "Brave-Browser", "Application", "brave.exe"),
            os.path.join(os.environ.get("ProgramFiles", ""), "Google", "Chrome", "Application", "chrome.exe"),
        ]
        for exe in candidates:
            if exe and os.path.isfile(exe):
                subprocess.Popen([exe, f"--app={url}", f"--window-size={w},{h}", f"--user-data-dir={profile}"])
                return
        os.startfile(url)
    elif IS_MAC:
        subprocess.Popen(["open", url])


def pick_and_queue_files_win() -> None:
    if not IS_WIN:
        return
    ps = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$d = New-Object System.Windows.Forms.OpenFileDialog; "
        "$d.Title = 'Send files via GlassBridge'; $d.Multiselect = $true; "
        "$top = New-Object System.Windows.Forms.Form; $top.TopMost = $true; "
        "if ($d.ShowDialog($top) -eq 'OK') { $d.FileNames | ForEach-Object { Write-Output $_ } }; "
        "$top.Dispose()"
    )
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        out = subprocess.check_output(["powershell", "-NoProfile", "-STA", "-Command", ps], text=True, timeout=180, creationflags=flags)
        paths = [Path(line.strip()) for line in out.splitlines() if line.strip() and Path(line.strip()).is_file()]
        if not paths:
            return
        targets = resolve_targets()
        if not targets:
            notify_desktop("Choose recipient", "Open GlassBridge and choose a paired phone first.")
            open_desktop_window(view="adb")
            return
        _, to_dir = get_dirs()
        for src in paths:
            dest = unique_path(to_dir, src.name)
            shutil.copy2(src, dest)
            sz = dest.stat().st_size
            STATS["sent_files"] += 1
            STATS["sent_bytes"] += sz
            publish_outgoing(dest, targets)
        notify_desktop("GlassBridge", f"Queued {len(paths)} file(s) for Phone" + (" (transfers paused)" if not CONN.allow_transfers() else ""))
    except Exception as e:
        log(f"File picker error: {e}")


def pick_folder_dialog(initial: str) -> str | None:
    if IS_WIN:
        si = initial.replace("'", "''")
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$f = New-Object System.Windows.Forms.FolderBrowserDialog; "
            "$f.Description = 'Choose default GlassBridge save folder'; $f.ShowNewFolderButton = $true; "
            f"if (Test-Path '{si}') {{ $f.SelectedPath = '{si}' }}; "
            "$top = New-Object System.Windows.Forms.Form; $top.TopMost = $true; "
            "if ($f.ShowDialog($top) -eq 'OK') { Write-Output $f.SelectedPath }; $top.Dispose()"
        )
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            return subprocess.check_output(["powershell", "-NoProfile", "-STA", "-Command", ps], text=True, timeout=120, creationflags=flags).strip() or None
        except Exception:
            return None
    elif IS_MAC:
        try:
            return subprocess.check_output(["osascript", "-e", 'POSIX path of (choose folder with prompt "Choose GlassBridge save folder")'], text=True, timeout=120).strip() or None
        except Exception:
            return None
    return None


def shortcut_command(startup=False):
    if FROZEN:
        return str(Path(sys.executable)), "--background" if startup else ""
    launcher = BASE_DIR / "GlassBridge.exe"
    if launcher.exists():
        return str(launcher), "--background" if startup else ""
    vbs=BASE_DIR/"GlassBridge.vbs"
    if vbs.exists():return str(Path(os.environ.get("WINDIR",r"C:\Windows"))/"System32"/"wscript.exe"), f'"{vbs}"' + (" --background" if startup else "")
    return (shutil.which("pythonw") or sys.executable), f'"{BASE_DIR / "launcher.py"}"' + (" --background" if startup else "")


def create_shortcut(startup=False):
    if not IS_WIN:return False
    exe,args=shortcut_command(startup)
    env=os.environ.copy()
    env.update(GB_SHORTCUT_TARGET=exe,GB_SHORTCUT_ARGS=args,GB_SHORTCUT_DIR=str(BASE_DIR),
        GB_SHORTCUT_ICON=str(UI_DIR/"icons"/"app.ico"),GB_SHORTCUT_STARTUP="1" if startup else "0")
    ps = r"""
    $w=New-Object -ComObject WScript.Shell
    $folder=if($env:GB_SHORTCUT_STARTUP -eq '1'){$w.SpecialFolders.Item('Startup')}else{$w.SpecialFolders.Item('Desktop')}
    $s=$w.CreateShortcut((Join-Path $folder 'GlassBridge.lnk'))
    $s.TargetPath=$env:GB_SHORTCUT_TARGET
    $s.Arguments=$env:GB_SHORTCUT_ARGS
    $s.WorkingDirectory=$env:GB_SHORTCUT_DIR
    $s.IconLocation=$env:GB_SHORTCUT_ICON
    $s.Save()
    """
    try:
        subprocess.run(["powershell","-NoProfile","-NonInteractive","-Command",ps],env=env,timeout=8,check=True,
            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        return True
    except Exception:return False


def set_startup(enabled: bool) -> bool:
    if IS_MAC:return set_launch_at_login(enabled,BASE_DIR/"server.py")
    if not IS_WIN:return False
    if not enabled:
        try:_startup_link_path().unlink(missing_ok=True);return True
        except OSError:return False
    return create_shortcut(startup=True)


def hotkey_loop() -> None:
    if not IS_WIN or os.environ.get("GB_NO_TRAY") == "1":
        return
    u = ctypes.windll.user32
    MOD = 0x0002 | 0x0004 | 0x4000
    for hid, ch in ((1, "G"), (2, "M"), (3, "Y"), (4, "D")):
        u.RegisterHotKey(None, hid, MOD, ord(ch))
    msg = ctypes.wintypes.MSG()
    try:
        while not STOP_EVENT.is_set():
            if u.PeekMessageW(ctypes.byref(msg), None, 0x0312, 0x0312, 1):
                if CONFIG.get("global_hotkeys", True):
                    hid = msg.wParam
                    if hid == 1:
                        open_desktop_window()
                    elif hid == 2:
                        r = launch_scrcpy("ghost")
                        if not r.get("ok"):
                            notify_desktop("GlassBridge Mirror", r.get("error", "Mirror failed"))
                    elif hid == 3:
                        t = get_system_clipboard().strip()
                        if t:
                            is_s, rsn = detect_sensitive(t)
                            add_history(t, source="pc", origin_id=CONFIG["host_id"], sensitive=is_s, sensitive_reason=rsn)
                            pass  # selected GlassBridge target handles clipboard
                            notify_desktop("Clipboard Synced", "Sensitive clip synced (not saved)" if is_s else t[:80])
                    elif hid == 4:
                        CONN.pause(0, "Paused via shortcut")
                        notify_desktop("GlassBridge Paused", "Connection paused until you resume.")
            else:
                time.sleep(0.08)
    finally:
        for hid in (1, 2, 3, 4):
            u.UnregisterHotKey(None, hid)


# ---------------------------------------------------------------------------
# Persistent Windows PowerShell Helper (Volume, Brightness, Screenshot)
# ---------------------------------------------------------------------------
_PS_LOCK = threading.Lock()
_PS_PROC = None

_PS_INIT = r"""
$ErrorActionPreference = 'SilentlyContinue'
$audioCode = @'
using System;
using System.Runtime.InteropServices;
[Guid("5CDF2C82-841E-4546-9722-0CF74078229A"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioEndpointVolume {
    int f0(); int f1(); int f2(); int f3();
    int SetMasterVolumeLevelScalar(float fLevel, Guid pguidEventContext);
    int f5();
    int GetMasterVolumeLevelScalar(out float pfLevel);
    int f7(); int f8(); int f9(); int f10();
    int SetMute([MarshalAs(UnmanagedType.Bool)] bool bMute, Guid pguidEventContext);
    int GetMute(out bool pbMute);
}
[Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDevice { int Activate(ref Guid iid, int dwClsCtx, IntPtr p, [MarshalAs(UnmanagedType.IUnknown)] out object o); }
[Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDeviceEnumerator { int f0(); int GetDefaultAudioEndpoint(int df, int role, out IMMDevice dev); }
[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")]
class MMDeviceEnumeratorComObject {}
public class GBAudio {
    static IAudioEndpointVolume Ep() {
        var en = (IMMDeviceEnumerator)(new MMDeviceEnumeratorComObject());
        IMMDevice dev; en.GetDefaultAudioEndpoint(0, 1, out dev);
        var iid = typeof(IAudioEndpointVolume).GUID; object obj; dev.Activate(ref iid, 23, IntPtr.Zero, out obj);
        return (IAudioEndpointVolume)obj;
    }
    public static int GetVol() { float v = 0; Ep().GetMasterVolumeLevelScalar(out v); return (int)Math.Round(v * 100); }
    public static void SetVol(int pct) { Ep().SetMasterVolumeLevelScalar(Math.Max(0, Math.Min(100, pct)) / 100f, Guid.Empty); }
    public static int GetMute() { bool m = false; Ep().GetMute(out m); return m ? 1 : 0; }
}
'@
try { Add-Type -TypeDefinition $audioCode -Language CSharp } catch {}
Write-Output "READY"; [Console]::Out.Flush()
while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line -or $line -eq "EXIT") { break }
    $parts = $line.Split(" "); $cmd = $parts[0]
    try {
        if ($cmd -eq "GET_SYS") {
            $vol = -1; $mute = 0; $bri = -1; $bat = -1; $chg = 0
            try { $vol = [GBAudio]::GetVol(); $mute = [GBAudio]::GetMute() } catch {}
            try { $b = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness | Select-Object -First 1; if ($b) { $bri = [int]$b.CurrentBrightness } } catch {}
            try { $p = Get-CimInstance -ClassName Win32_Battery | Select-Object -First 1; if ($p) { $bat = [int]$p.EstimatedChargeRemaining; $chg = if ($p.BatteryStatus -eq 2) { 1 } else { 0 } } } catch {}
            Write-Output "$vol,$mute,$bri,$bat,$chg"
        }
        elseif ($cmd -eq "SET_VOL") { [GBAudio]::SetVol([int]$parts[1]); Write-Output "OK" }
        elseif ($cmd -eq "SET_BRI") {
            $lvl = [Math]::Max(5, [Math]::Min(100, [int]$parts[1]))
            $m = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods | Select-Object -First 1
            if ($m) { Invoke-CimMethod -InputObject $m -MethodName WmiSetBrightness -Arguments @{Timeout=1; Brightness=$lvl} | Out-Null; Write-Output "OK" }
            else { Write-Output "UNSUPPORTED" }
        }
        elseif ($cmd -eq "SHOT") {
            $dest = $line.Substring(5)
            Add-Type -AssemblyName System.Windows.Forms, System.Drawing
            $bounds = [System.Windows.Forms.SystemInformation]::VirtualScreen
            $bmp = New-Object System.Drawing.Bitmap $bounds.Width, $bounds.Height
            $g = [System.Drawing.Graphics]::FromImage($bmp)
            $g.CopyFromScreen($bounds.Left, $bounds.Top, 0, 0, $bounds.Size)
            $bmp.Save($dest, [System.Drawing.Imaging.ImageFormat]::Png)
            $g.Dispose(); $bmp.Dispose(); Write-Output "OK"
        }
        else { Write-Output "UNKNOWN" }
    } catch { Write-Output "ERR" }
    [Console]::Out.Flush()
}
"""


def ps_cmd(cmd: str) -> str:
    if not IS_WIN:return "UNSUPPORTED"
    with _PS_LOCK:
        try:
            sf=BASE_DIR/".gb_sys_worker.ps1"
            if not sf.exists() or sf.read_text(encoding="utf-8")!=_PS_INIT:sf.write_text(_PS_INIT,encoding="utf-8")
            # Child exists only for this explicitly requested system action; no invisible CMD forever.
            result=subprocess.run(["powershell","-NoProfile","-ExecutionPolicy","Bypass","-File",str(sf)],
                input=cmd+"\n",capture_output=True,text=True,errors="replace",timeout=12,
                creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            lines=[x.strip() for x in result.stdout.splitlines() if x.strip() and x.strip()!="READY"]
            return lines[0] if lines else "ERR"
        except (OSError,subprocess.SubprocessError):return "ERR"


def get_system_status() -> dict:
    return SYS_CTRL.get_status()

def _legacy_get_system_status() -> dict:
    if IS_WIN:
        parts = ps_cmd("GET_SYS").split(",")
        if len(parts) == 5:
            try:
                return {"volume": int(parts[0]), "muted": parts[1] == "1", "brightness": int(parts[2]), "battery": int(parts[3]), "charging": parts[4] == "1", "platform": "windows"}
            except ValueError:
                pass
    elif IS_MAC:
        try:
            out = subprocess.check_output(["osascript", "-e", 'output volume of (get volume settings) & "," & output muted of (get volume settings)'], timeout=2).decode().strip().split(",")
            return {"volume": int(out[0].strip()), "muted": out[1].strip().lower() == "true", "brightness": -1, "battery": -1, "charging": False, "platform": "macos"}
        except Exception:
            pass
    return {"volume": -1, "muted": False, "brightness": -1, "battery": -1, "charging": False, "platform": sys.platform}


def win_vk(vk: int) -> None:
    if IS_WIN:
        u = ctypes.windll.user32
        u.keybd_event(vk, 0, 0, 0)
        u.keybd_event(vk, 0, 2, 0)


def media_action(action: str) -> bool:
    vk = {"play_pause": 0xB3, "next": 0xB0, "prev": 0xB1, "stop": 0xB2, "mute": 0xAD, "vol_up": 0xAF, "vol_down": 0xAE}
    if IS_WIN and action in vk:
        win_vk(vk[action])
        return True
    if IS_MAC and action == "mute":
        subprocess.Popen(["osascript", "-e", "set volume output muted not (output muted of (get volume settings))"])
        return True
    return False


def power_action(action: str, target_id=None) -> dict:
    if IS_WIN:
        if action == "lock":
            ctypes.windll.user32.LockWorkStation()
            return {"ok": True, "message": "PC locked"}
        if action == "screen_off":
            ctypes.windll.user32.PostMessageW(0xFFFF, 0x0112, 0xF170, 2)
            return {"ok": True, "message": "Display sleeping"}
        if action == "open_folder":
            subprocess.Popen(["explorer", str(get_dirs()[0].parent)])
            return {"ok": True, "message": "Opened drop folder"}
        if action == "screenshot":
            _, to_dir = get_dirs()
            fname = f"PC_Shot_{time.strftime('%Y%m%d_%H%M%S')}.png"
            dest = to_dir / fname
            if SYS_CTRL.screenshot(dest):
                sz = dest.stat().st_size
                STATS["sent_files"] += 1
                STATS["sent_bytes"] += sz
                if CONN.allow_transfers():
                    pass  # V4 does not bypass recipient routing via ADB.
                    publish_outgoing(dest, resolve_targets(target_id) if target_id else None)
                return {"ok": True, "filename": fname, "message": f"Saved {fname}"}
            return {"ok": False, "error": "Screenshot failed"}
    elif IS_MAC:
        if action == "open_folder":
            subprocess.Popen(["open", str(get_dirs()[0].parent)])
            return {"ok": True, "message": "Opened drop folder"}
        if action == "screenshot":
            _, to_dir = get_dirs()
            fname = f"Mac_Shot_{time.strftime('%Y%m%d_%H%M%S')}.png"
            dest = to_dir / fname
            subprocess.run(["screencapture", "-x", str(dest)], timeout=5, check=False)
            if dest.exists():
                sz = dest.stat().st_size
                publish_outgoing(dest, resolve_targets(target_id) if target_id else None)
                return {"ok": True, "filename": fname, "message": f"Saved {fname}"}
    return {"ok": False, "error": f"Unsupported action: {action}"}


def touchpad_action(payload: dict) -> bool:
    return INPUT_ENGINE.handle(payload)

# ---------------------------------------------------------------------------
# Optional ADB & scrcpy Helpers (never auto-enabled without user action)
# ---------------------------------------------------------------------------
_ADB_CACHED_CONNECTED = False
_ADB_CACHED_SERIAL = ""
_ADB_SUSPENDED = False
_ADB_LOCK = threading.RLock()
_ADB_BATTERY = {}
_TOOL_VERSIONS = {}
_MDNS_CACHE = (0.0, [])
_MIRROR_LOCK = threading.Lock()
_MIRROR_PROCESS = None
_MIRROR_LAST_ERROR = ""


def find_bin(name: str) -> str | None:
    """Prefer managed local tools over stale copies installed on PATH."""
    exe = name + (".exe" if IS_WIN else "")
    local = BASE_DIR / "tools"
    candidates = [local / ("platform-tools" if name == "adb" else "scrcpy") / exe,
                  local / exe]
    if IS_WIN:
        root = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
        if name == "adb":
            sdk = os.environ.get("ANDROID_SDK_ROOT") or os.environ.get("ANDROID_HOME")
            if sdk:
                candidates.append(Path(sdk) / "platform-tools" / exe)
            candidates.append(root / "Android" / "Sdk" / "platform-tools" / exe)
        candidates.append(root / "Microsoft" / "WinGet" / "Links" / exe)
        packages = root / "Microsoft" / "WinGet" / "Packages"
        prefixes = ("Google.PlatformTools", "Genymobile.scrcpy") if name == "adb" else ("Genymobile.scrcpy",)
        for prefix in prefixes:
            for package in sorted(packages.glob(prefix + "*"), reverse=True):
                candidates.extend(sorted(package.rglob(exe), reverse=True))
    for path in candidates:
        if path.is_file():
            return str(path.resolve())
    return shutil.which(name)


def _tool_version(name: str) -> str:
    path = find_bin(name)
    if not path:
        return ""
    try:
        key = (path, Path(path).stat().st_mtime_ns)
        if key not in _TOOL_VERSIONS:
            result = subprocess.run([path, "version" if name == "adb" else "--version"],
                cwd=str(Path(path).parent), capture_output=True, text=True, errors="replace",
                timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            out = result.stdout + "\n" + result.stderr
            match = re.search(r"(?im)^Version\s+([\d.]+)" if name == "adb" else r"(?im)^scrcpy\s+([\d.]+)", out)
            _TOOL_VERSIONS[key] = match.group(1) if match else ("legacy/unknown" if name == "adb" else "unknown")
        return _TOOL_VERSIONS[key]
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def _short_adb_error(out: str) -> str:
    low = out.lower()
    if ("android debug bridge" in low and ("usage:" in low or "adb help" in low or "commands:" in low)) or "unknown command pair" in low:
        return "Old ADB does not support wireless pairing. Close GlassBridge, run INSTALL_ADB_SCRCPY.bat, then reopen it."
    if "more than one device" in low:
        return "Multiple ADB devices found. Unplug other phones or disconnect unused ADB devices."
    if "unauthorized" in low:
        return "Unlock the phone and approve the USB debugging permission."
    if "failed to authenticate" in low or "authentication failed" in low:
        return "Authorization failed. Pair again from Wireless debugging on the phone."
    if "connection refused" in low or "actively refused" in low or "10061" in low:
        return "Phone refused the connection. Check the current IP and CONNECTION port on the Wireless debugging main screen."
    if "timed out" in low or "10060" in low:
        return "Connection timed out. Check the phone IP, Wi-Fi/hotspot and wireless debugging."
    return " ".join(out.split())[:280] or "ADB did not return a result."


def run_adb(args: list[str], timeout: int = 8) -> tuple[bool, str]:
    adb = find_bin("adb")
    if not adb:
        return False, "ADB not installed. Run INSTALL_ADB_SCRCPY.bat."
    try:
        res = subprocess.run([adb] + args, cwd=str(Path(adb).parent), capture_output=True,
            text=True, errors="replace", timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = (res.stdout + "\n" + res.stderr).strip()
        return res.returncode == 0, out
    except subprocess.TimeoutExpired:
        return False, "ADB timed out. Check Wi-Fi/hotspot and unlock the phone."
    except Exception as e:
        return False, str(e)


def _parse_adb_devices(out: str) -> list[dict]:
    devices = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 2 or parts[1] not in ("device", "offline", "unauthorized", "recovery", "sideload"):
            continue
        serial, state = parts[:2]
        # Only the authenticated, normal Android device is usable.
        model = next((p.split(":", 1)[1].replace("_", " ") for p in parts[2:] if p.startswith("model:")), serial)
        transport = "Wi-Fi" if ":" in serial or "_adb-tls-connect" in serial else "USB"
        if serial.startswith("emulator-"):
            transport = "Emulator"
        devices.append({"serial": serial, "model": model, "state": state, "transport": transport})
    return devices


def _adb_devices():
    ok, out = run_adb(["devices", "-l"], timeout=5)
    return (_parse_adb_devices(out), "") if ok else ([], _short_adb_error(out))


def _phone_ip(value):
    # Android IPv4 addresses are sufficient for this UI. Never accept shell flags or URLs.
    try:
        addr = ipaddress.IPv4Address(str(value).strip())
        if addr.is_loopback or addr.is_multicast or addr.is_unspecified or addr.is_reserved:
            return ""
        return str(addr)
    except (ValueError, TypeError):
        return ""


def _phone_port(value):
    try:
        port = int(value)
        return port if 1 <= port <= 65535 else None
    except (ValueError, TypeError):
        return None


def _endpoint(ip, port):
    return f"{ip}:{port}"


def _mdns_services(force=True):
    global _MDNS_CACHE
    if not force and time.monotonic() - _MDNS_CACHE[0] < 25:
        return _MDNS_CACHE[1]
    ok, out = run_adb(["mdns", "services"], timeout=5)
    services = []
    if ok:
        for line in out.splitlines():
            parts = line.split()
            if len(parts) < 3 or "_adb-tls-connect._tcp" not in parts[-2]:
                continue
            ip, sep, port = parts[-1].rpartition(":")
            if sep and _phone_ip(ip) and _phone_port(port):
                services.append({"name": parts[0], "ip": ip, "port": int(port)})
    _MDNS_CACHE = (time.monotonic(), services)
    return services


def _wireless_for_ip(devices, ip, port=None):
    if not ip:
        return None
    connected = [d for d in devices if d["state"] == "device" and d["transport"] == "Wi-Fi"]
    direct = next((d for d in connected if d["serial"].startswith(ip + ":")
                   and (port is None or d["serial"] == _endpoint(ip, port))), None)
    if direct:
        return direct
    # Auto-connect may be represented by the mDNS instance name rather than IP:port.
    named = [d for d in connected if "_adb-tls-connect" in d["serial"]]
    if not named:
        return None
    services = [d for d in _mdns_services(force=False) if d["ip"] == ip and (port is None or d["port"] == port)]
    for service in services:
        for d in named:
            instance = d["serial"].split("._adb-tls-connect")[0].rstrip(".")
            if instance == service["name"].split("._adb-tls-connect")[0].rstrip("."):
                return d
    return None


def adb_status(battery: bool = True) -> dict:
    global _ADB_CACHED_CONNECTED, _ADB_CACHED_SERIAL
    with _ADB_LOCK:
        adb, scrcpy = find_bin("adb"), find_bin("scrcpy")
        info = {"adb_installed": bool(adb), "scrcpy_installed": bool(scrcpy), "connected": False,
                "devices": [], "all_devices": [], "model": "", "battery": -1, "charging": False,
                "phone_ip": CONFIG.get("phone_ip", ""), "phone_port": CONFIG.get("phone_port", 5555),
                "adb_version": _tool_version("adb") if adb else "", "scrcpy_version": _tool_version("scrcpy") if scrcpy else "",
                "transport": "", "suspended": _ADB_SUSPENDED, "mirror_error": _MIRROR_LAST_ERROR}
        _ADB_CACHED_CONNECTED, _ADB_CACHED_SERIAL = False, ""
        if not adb:
            return info
        all_devs, error = _adb_devices()
        info["all_devices"] = all_devs
        info["error"] = error
        if _ADB_SUSPENDED or not CONN.is_accepting_traffic():
            return info
        valid = [d for d in all_devs if d["state"] == "device" and d["transport"] != "Emulator"]
        preferred = _wireless_for_ip(valid, CONFIG.get("phone_ip", "")) if CONFIG.get("phone_ip") else None
        if preferred:
            valid = [preferred] + [d for d in valid if d != preferred]
        elif len(valid) > 1:
            info["error"] = "Multiple active devices. Connect to your phone IP explicitly or unplug other devices."
            return info
        info["devices"] = valid
        if valid:
            device = valid[0]
            serial = device["serial"]
            _ADB_CACHED_SERIAL, _ADB_CACHED_CONNECTED = serial, True
            info.update(connected=True, model=device["model"], transport=device["transport"])
            cached = _ADB_BATTERY.get(serial)
            if battery and (not cached or time.monotonic() - cached[0] > 40):
                ok, out = run_adb(["-s", serial, "shell", "dumpsys", "battery"], timeout=3)
                match = re.search(r"level:\s*(\d+)", out) if ok else None
                cached = (time.monotonic(), int(match.group(1)) if match else -1,
                          bool(ok and re.search(r"(AC|USB|Wireless) powered:\s*true", out, re.I)))
                _ADB_BATTERY[serial] = cached
            if cached:
                _, info["battery"], info["charging"] = cached
        elif not error:
            if any(d["state"] == "unauthorized" for d in all_devs):
                info["error"] = "Unlock the phone and approve USB debugging."
            elif any(d["state"] == "offline" for d in all_devs):
                info["error"] = "ADB device is offline. Toggle Wireless debugging off/on and reconnect."
        return info


def _save_adb_target(ip, port, mode):
    with CONFIG_LOCK:
        CONFIG.update(phone_ip=ip, phone_port=port, adb_connection_mode=mode)
        save_config(CONFIG)


def _connect_wireless(ip, port, mode="tls"):
    global _ADB_SUSPENDED
    endpoint = _endpoint(ip, port)
    # ADB's exit status alone is not proof that the phone is usable.
    ok, out = run_adb(["connect", endpoint], timeout=9)
    devices, error = _adb_devices()
    if _wireless_for_ip(devices, ip, port):
        if not CONN.is_accepting_traffic():
            run_adb(["disconnect", endpoint], timeout=5)
            return {"ok": False, "error": "GlassBridge was paused during connection."}
        _ADB_SUSPENDED = False
        _save_adb_target(ip, port, mode)
        adb_status(battery=False)
        return {"ok": True, "output": f"Wireless ADB connected: {endpoint}", "ip": ip, "port": port}
    return {"ok": False, "error": _short_adb_error(error or out) + " Check the connection port (not the pairing port)."}


def adb_connect_wireless(ip, port, mode="tls"):
    with _ADB_LOCK:
        return _connect_wireless(ip, port, mode)


def adb_pair_wireless(ip, port, code):
    global _ADB_SUSPENDED
    with _ADB_LOCK:
        version = _tool_version("adb")
        if version == "legacy/unknown" or (version.split(".")[0].isdigit() and int(version.split(".")[0]) < 30):
            return {"ok": False, "error": "Your ADB is too old. Run INSTALL_ADB_SCRCPY.bat, then restart GlassBridge."}
        ok, out = run_adb(["pair", _endpoint(ip, port), code], timeout=15)
        if not ok or "successfully paired" not in out.lower():
            return {"ok": False, "error": _short_adb_error(out).replace(code, "[code]")}
        _ADB_SUSPENDED = False
        # The pairing service has a different (short-lived) port.
        # Use an actual advertised TLS connection service, only on the provided IP.
        services = []
        for attempt in range(2):
            services = [d for d in _mdns_services() if d["ip"] == ip]
            if services:
                break
            if attempt == 0:
                time.sleep(0.5)
        if len(services) == 1 and services[0]["port"] != port:
            result = _connect_wireless(ip, services[0]["port"])
            if result["ok"]:
                result["output"] = "Paired and connected wirelessly."
                result["paired"] = True
                return result
        # Some networks block mDNS. A pairing succeeded; do not claim a connection.
        devices, _ = _adb_devices()
        connected = _wireless_for_ip(devices, ip)
        if connected:
            actual_port = _phone_port(connected["serial"].rpartition(":")[2])
            if actual_port and actual_port != port:
                _save_adb_target(ip, actual_port, "tls")
                return {"ok": True, "paired": True, "connected": True, "ip": ip, "port": actual_port,
                        "output": "Paired and connected wirelessly."}
        with CONFIG_LOCK:
            CONFIG.update(phone_ip=ip, phone_port=0, adb_connection_mode="tls")
            save_config(CONFIG)
        return {"ok": True, "paired": True, "needs_connect": True, "ip": ip,
                "output": "Paired! Now enter IP & port from the main Wireless debugging screen, then Connect."}


def adb_discover_wireless(ip=""):
    services = _mdns_services()
    if ip:
        services = [d for d in services if d["ip"] == ip]
    return {"ok": True, "services": services, "output":
            "Select a discovered connection port; the phone must already be paired."
            if services else "No wireless debugging service found. Use the phone's main Wireless debugging IP & port manually."}


def adb_usb_to_wifi(ip):
    # Legacy fallback only after the user explicitly accepts the security tradeoff.
    with _ADB_LOCK:
        devices, error = _adb_devices()
        usb = [d for d in devices if d["transport"] == "USB" and d["state"] == "device"]
        if len(usb) != 1:
            return {"ok": False, "error": error or "Plug in exactly one phone and approve USB debugging first."}
        ok, out = run_adb(["-s", usb[0]["serial"], "tcpip", "5555"], timeout=8)
        if not ok or "restarting" not in out.lower():
            return {"ok": False, "error": _short_adb_error(out)}
        time.sleep(1.0)
        result = _connect_wireless(ip, 5555, "legacy")
        if not result["ok"]:
            result["error"] += " USB TCP mode was enabled; if no longer needed, reboot the phone or switch ADB back to USB."
        return result


def adb_disconnect(manual=True) -> tuple[bool, str]:
    global _ADB_CACHED_CONNECTED, _ADB_CACHED_SERIAL, _ADB_SUSPENDED
    with _ADB_LOCK:
        if manual:
            _ADB_SUSPENDED = True
            with CONFIG_LOCK:
                CONFIG["auto_adb_reconnect"] = False
                save_config(CONFIG)
        stop_mirror()
        ok, out = run_adb(["disconnect"], timeout=5)
        _ADB_CACHED_CONNECTED, _ADB_CACHED_SERIAL = False, ""
        return ok, "Wireless ADB disconnected in GlassBridge. For full shutdown, turn off Wireless debugging on the phone." if ok else _short_adb_error(out)


def _adb_reconnect_loop():
    while not STOP_EVENT.wait(20):
        if _ADB_SUSPENDED or not CONFIG.get("auto_adb_reconnect") or not CONN.is_accepting_traffic() or CONN.snapshot()["low_power"]:
            continue
        ip = _phone_ip(CONFIG.get("phone_ip", ""))
        if not ip:
            continue
        with _ADB_LOCK:
            if _ADB_SUSPENDED or not CONFIG.get("auto_adb_reconnect") or not CONN.is_accepting_traffic():
                continue
            devices, _ = _adb_devices()
            if _wireless_for_ip(devices, ip):
                adb_status(battery=False)
                continue
            mode = CONFIG.get("adb_connection_mode", "tls")
            port = _phone_port(CONFIG.get("phone_port"))
            if mode == "tls":
                services = [d for d in _mdns_services() if d["ip"] == ip]
                if len(services) == 1:
                    port = services[0]["port"]
            if port:
                _connect_wireless(ip, port, mode)


def adb_push_clipboard(text: str, open_link: bool = False) -> bool:
    if not CONN.allow_clipboard() or _ADB_SUSPENDED:
        return False
    serial = _ADB_CACHED_SERIAL
    if not serial:
        st = adb_status()
        if not st["connected"]:
            return False
        serial = st["devices"][0]["serial"]
    if open_link and re.match(r"^https?://", text.strip(), re.I):
        return run_adb(["-s", serial, "shell", f"am start -a android.intent.action.VIEW -d {shlex.quote(text.strip())}"], timeout=5)[0]
    return run_adb(["-s", serial, "shell", f"cmd clipboard set text {shlex.quote(text)}"], timeout=5)[0]


def adb_push_file(fp: Path) -> tuple[bool, str]:
    if not CONN.allow_transfers() or _ADB_SUSPENDED:
        return False, "ADB transfers paused"
    st = adb_status(battery=False)
    if not st["connected"]:
        return False, "No ADB device connected"
    serial = st["devices"][0]["serial"]
    remote = f"/sdcard/Download/GlassBridge/{fp.name}"
    run_adb(["-s", serial, "shell", "mkdir -p /sdcard/Download/GlassBridge"], timeout=6)
    ok, out = run_adb(["-s", serial, "push", str(fp), remote], timeout=300)
    if ok:
        uri = "file://" + urllib.parse.quote(remote)
        run_adb(["-s", serial, "shell", f"am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE -d {shlex.quote(uri)}"], timeout=5)
        if CONFIG.get("adb_notify_phone", True):
            tag = f"gb_{int(time.time())}"
            run_adb(["-s", serial, "shell", f"cmd notification post -S bigtext -t 'GlassBridge · Saved' {tag} {shlex.quote(fp.name)}"], timeout=4)
        broadcast("delivery", {"filename": fp.name, "via": "adb"})
        return True, f"Delivered to Gallery ({fp.name})"
    return False, out


def stop_mirror():
    global _MIRROR_PROCESS
    with _MIRROR_LOCK:
        proc = _MIRROR_PROCESS
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
        _MIRROR_PROCESS = None


def _mirror_args(mode, quality):
    if mode.startswith("camera"):
        # Let the Android camera choose a supported size rather than forcing 1920x1080.
        settings = {"fast": ("1024", "2M", "30"), "balanced": ("1280", "4M", "30"),
                    "high": ("1920", "6M", "30")}
        size, bitrate, fps = settings.get(quality, settings["fast"])
        return ["--video-source=camera", "--camera-facing=" + ("front" if mode == "camera_front" else "back"),
                "--max-size=" + size, "--camera-fps=" + fps, "--video-bit-rate=" + bitrate,
                "--no-audio", "--video-codec=h264"]
    settings = {"fast": ("1024", "2M", "30"), "balanced": ("1280", "4M", "60"),
                "high": ("1920", "8M", "60")}
    size, bitrate, fps = settings.get(quality, settings["balanced"])
    args = ["--max-size=" + size, "--max-fps=" + fps, "--video-bit-rate=" + bitrate,
            "--no-audio", "--video-codec=h264"]
    if mode == "ghost":
        args += ["-S", "--stay-awake"]
    return args


def launch_scrcpy(mode: str = "ghost", quality: str = "balanced") -> dict:
    global _MIRROR_PROCESS, _MIRROR_LAST_ERROR
    if mode not in ("normal", "ghost", "camera", "camera_front"):
        return {"ok": False, "error": "Unknown mirror mode"}
    if not CONN.is_accepting_traffic() or _ADB_SUSPENDED:
        return {"ok": False, "error": "Resume GlassBridge and connect ADB first."}
    adb, scrcpy = find_bin("adb"), find_bin("scrcpy")
    if not adb or not scrcpy:
        return {"ok": False, "error": "Close GlassBridge and run INSTALL_ADB_SCRCPY.bat first."}
    version = _tool_version("scrcpy")
    if version.split(".")[0].isdigit() and (int(version.split(".")[0]) < 2 or (mode.startswith("camera") and re.match(r"^2\.[01](?:\.|$)", version))):
        return {"ok": False, "error": "scrcpy is too old. Run INSTALL_ADB_SCRCPY.bat first."}
    st = adb_status(battery=False)
    if not st["connected"]:
        return {"ok": False, "error": st.get("error") or "Connect phone via ADB first."}
    serial = st["devices"][0]["serial"]
    if mode.startswith("camera"):
        ok, out = run_adb(["-s", serial, "shell", "getprop", "ro.build.version.sdk"], timeout=3)
        if ok and out.strip().isdigit() and int(out.strip()) < 31:
            return {"ok": False, "error": "Camera mirroring needs Android 12 or newer."}
    with _MIRROR_LOCK:
        if _MIRROR_PROCESS and _MIRROR_PROCESS.poll() is None:
            return {"ok": False, "error": "A mirror is already running. Close its window or click Stop mirror first."}
        _MIRROR_LAST_ERROR = ""
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        log_path = LOG_DIR / "scrcpy.log"
        args = [scrcpy, "-s", serial, "--window-title=GlassBridge - " + ("Camera" if mode.startswith("camera") else "Phone Mirror")]
        args += _mirror_args(mode, quality)
        env = os.environ.copy()
        env["ADB"] = adb
        env["PATH"] = str(Path(adb).parent) + os.pathsep + env.get("PATH", "")
        try:
            with log_path.open("wb") as lf:
                proc = subprocess.Popen(args, cwd=str(Path(scrcpy).parent), env=env,
                    stdout=lf, stderr=subprocess.STDOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            _MIRROR_PROCESS = proc
        except (OSError, ValueError) as e:
            return {"ok": False, "error": "Could not start scrcpy: " + str(e)[:180]}

    def monitor():
        global _MIRROR_LAST_ERROR
        rc = proc.wait()
        if rc:
            try:
                lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
                details = " ".join(line for line in lines if "ERROR" in line.upper()) or " ".join(lines[-4:])
            except OSError:
                details = ""
            with _MIRROR_LOCK:
                if _MIRROR_PROCESS is proc:
                    _MIRROR_LAST_ERROR = ("scrcpy stopped: " + details[:230] +
                        " | Close other camera apps, unlock phone, try Fast or USB. See logs/scrcpy.log.")
    threading.Thread(target=monitor, daemon=True).start()
    # Catch immediate failures without claiming that a spawned process has a working video stream.
    time.sleep(0.9)
    if proc.poll() is not None:
        return {"ok": False, "error": _MIRROR_LAST_ERROR or "scrcpy exited. See logs/scrcpy.log for the reason."}
    return {"ok": True, "message": f"Starting {mode.replace('_', ' ')} over {st['transport']}. If it fails, check the status below."}


# ---------------------------------------------------------------------------
# File Utilities
# ---------------------------------------------------------------------------
def safe_filename(name: str) -> str:
    name = urllib.parse.unquote(name or "file.bin").replace("\\", "/").split("/")[-1]
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(". ")
    return name or f"file_{int(time.time())}.bin"


def unique_path(folder: Path, filename: str) -> Path:
    dest = folder / filename
    stem, suf, i = dest.stem, dest.suffix, 1
    while dest.exists():
        dest = folder / f"{stem}_{i}{suf}"
        i += 1
    return dest


def human_size(num: float) -> str:
    for u in ("B", "KB", "MB", "GB", "TB"):
        if num < 1024.0:
            return f"{num:.0f} {u}" if u == "B" else f"{num:.1f} {u}"
        num /= 1024.0
    return f"{num:.1f} PB"


def list_files(direction: str) -> list[dict]:
    fdir, tdir = get_dirs()
    folder = fdir if direction == "from_phone" else tdir
    items = []
    for p in folder.iterdir():
        if p.is_file() and not p.name.endswith(".gbpart"):
            st = p.stat()
            mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
            items.append({
                "name": p.name, "size": st.st_size, "size_fmt": human_size(st.st_size),
                "mtime": st.st_mtime, "time_fmt": time.strftime("%b %d, %H:%M", time.localtime(st.st_mtime)),
                "mime": mime, "is_image": mime.startswith("image/"), "is_video": mime.startswith("video/"),
                "direction": direction,
            })
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return items


# ---------------------------------------------------------------------------
# HTTP Request Handler
# ---------------------------------------------------------------------------
class GlassHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _is_local(self) -> bool:
        return self.client_address[0] in ("127.0.0.1", "::1") and not self.headers.get("Authorization")

    def parse_request(self):
        if not super().parse_request():
            return False
        self.connection.settimeout(75)
        ip = self.client_address[0]
        if not NET.allowed_peer(ip, CONFIG.get("internet_mode", True)):
            self.close_connection = True
            self._send_json({"ok":False,"error":"Only trusted local subnet or active Tailscale network is supported."},403)
            return False
        # Do not allow another website's browser to invoke the trusted loopback UI.
        if ip in ("127.0.0.1","::1") and not self.headers.get("Authorization"):
            host = self.headers.get("Host","").split(":")[0].lower()
            origin = self.headers.get("Origin","")
            if host not in ("127.0.0.1","localhost") or (origin and origin not in ("http://"+self.headers.get("Host",""),)):
                self.close_connection = True
                self._send_json({"ok":False,"error":"Local UI origin rejected"},403)
                return False
        return True

    def _parsed(self):
        return urllib.parse.urlparse(self.path)

    def _query(self) -> dict[str, str]:
        return dict(urllib.parse.parse_qsl(self._parsed().query))

    def _extract_token(self) -> str:
        auth = self.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        tok = self.headers.get("X-Token", "").strip()
        if tok:
            return tok
        for part in self.headers.get("Cookie", "").split(";"):
            if "=" in part:
                k, v = part.strip().split("=", 1)
                if k == "gb_token":
                    return v.strip()
        return ""

    def _auth_device(self) -> dict | None:
        if self._is_local():
            return {"local": True, "device_id": CONFIG["host_id"], "device_name": CONFIG["device_name"], "permissions": {}}
        return SECURITY.authenticate_token(
            self._extract_token(),
            client_ip=self.client_address[0],
            allow_legacy=bool(CONFIG.get("allow_legacy_v2_token", False)),
        )

    def _send_bytes(self, data: bytes, ctype: str, status: int = 200, extra: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        if status >= 400:
            self.close_connection = True
            self.send_header("Connection","close")
        if extra:
            for k, v in extra.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _send_json(self, obj: dict, status: int = 200, extra: dict | None = None):
        self._send_bytes(json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", status, extra)

    def _read_json(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length", 0))
            if n <= 0 or n > 1024 * 1024:
                self.close_connection = True
                return {}
            obj = json.loads(self.rfile.read(n).decode("utf-8"))
            return obj if isinstance(obj, dict) else {}
        except (ValueError, OSError):
            self.close_connection = True
            return {}

    def _serve_static(self, rel: str):
        target = (UI_DIR / rel).resolve()
        try:
            target.relative_to(UI_DIR.resolve())
        except ValueError:
            return self._send_bytes(b"Forbidden", "text/plain", 403)
        if not target.is_file():
            return self._send_bytes(b"Not Found", "text/plain", 404)
        mime = {".js": "application/javascript; charset=utf-8", ".json": "application/manifest+json; charset=utf-8", ".html": "text/html; charset=utf-8"}.get(target.suffix, mimetypes.guess_type(target.name)[0] or "application/octet-stream")
        self._send_bytes(target.read_bytes(), mime)

    def _safe_drop_file(self, direction: str, name: str) -> Path | None:
        if direction not in ("from_phone", "to_phone"):
            return None
        fdir, tdir = get_dirs()
        folder = (fdir if direction == "from_phone" else tdir).resolve()
        cand = (folder / os.path.basename(urllib.parse.unquote(name))).resolve()
        try:
            cand.relative_to(folder)
        except ValueError:
            return None
        return cand if cand.is_file() else None

    def _stream_file(self, fp: Path, download: bool):
        size = fp.stat().st_size
        mime = mimetypes.guess_type(fp.name)[0] or "application/octet-stream"
        disp = "attachment" if download else "inline"
        enc = urllib.parse.quote(fp.name)
        rng = self.headers.get("Range")
        start, end, status = 0, size - 1, 200
        if rng and rng.startswith("bytes=") and size > 0:
            s_s, e_s = rng[6:].split(",")[0].strip().split("-", 1)
            if s_s:
                start = max(0, int(s_s))
            if e_s:
                end = min(size - 1, int(e_s))
            if start > end or start >= size:
                return self._send_bytes(b"", "text/plain", 416, {"Content-Range": f"bytes */{size}"})
            status = 206
        total = max(0, end - start + 1) if size > 0 else 0
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(total))
        self.send_header("Content-Disposition", f"{disp}; filename*=UTF-8''{enc}")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        try:
            with open(fp, "rb") as f:
                f.seek(start)
                rem = total
                while rem > 0:
                    buf = f.read(min(1024 * 1024, rem))
                    if not buf:
                        break
                    self.wfile.write(buf)
                    rem -= len(buf)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _public_config(self) -> dict:
        skip = {"legacy_token"}
        with CONFIG_LOCK:
            return {k: v for k, v in CONFIG.items() if k not in skip}

    # -------------------- GET --------------------
    def do_GET(self):
        p, q = self._parsed().path, self._query()
        if p in ("/manifest.json", "/sw.js") or p.startswith("/icons/"):
            return self._serve_static(p.lstrip("/"))
        if p == "/":
            return self._serve_static("desktop.html" if (self._is_local() and q.get("view") != "mobile") else "mobile.html")
        if p in ("/m", "/mobile"):
            return self._serve_static("mobile.html")
        if p == "/desktop":
            return self._serve_static("desktop.html") if self._is_local() else self._send_bytes(b"Local only", "text/plain", 403)
        if p == "/island":
            return self._serve_static("island.html") if self._is_local() else self._send_bytes(b"Local only", "text/plain", 403)
        if p == "/dock":
            return self._serve_static("dock.html") if self._is_local() else self._send_bytes(b"Local only", "text/plain", 403)
        if p == "/api/health":
            return self._send_json({
                "ok": True,
                "type": "glassbridge_host",
                "version": 3,
                "app_version": VERSION,
                "id": CONFIG["host_id"],
                "name": CONFIG["device_name"],
                "platform": "windows" if IS_WIN else ("macos" if IS_MAC else sys.platform),
                "port": CONFIG["port"],
                "state": CONN.snapshot()["state"],
                "uptime": int(time.time() - START_TIME),
            })

        dev = self._auth_device()
        if not dev:
            return self._send_json({"ok": False, "error": "Unauthorized — pair device first"}, 401)

        if not self._is_local() and p not in ("/api/info","/api/state","/api/devices","/api/system","/api/files","/api/clipboard","/api/events","/api/transfers/pending","/api/notes") and not p.startswith("/api/download/"):
            return self._send_json({"ok":False,"error":"Desktop only"},403)
        if p == "/api/info":
            ip, port = active_ip(), CONFIG["port"]
            pc = SECURITY.get_pair_code() if self._is_local() else None
            return self._send_json({
                "ok": True,
                "version": 3,
                "app_version": VERSION,
                "host_id": CONFIG["host_id"],
                "device_name": CONFIG["device_name"],
                "platform": "windows" if IS_WIN else ("macos" if IS_MAC else sys.platform),
                "ip": ip,
                "all_ips": get_lan_ips(),
                "port": port,
                "is_local": self._is_local(),
                "pair": {**pc, "uri": build_pair_uri(), "web_url": f"http://{ip}:{port}/m"} if pc else None,
                "connection": CONN.snapshot(),
                "phones": connected_phones() if self._is_local() else [],
                "paired_devices": SECURITY.list_devices() if self._is_local() else [],
                "stats": dict(STATS),
                "tray_active": bool(TRAY_REF and TRAY_REF[0].active),
                "config": self._public_config() if self._is_local() else {},
                "internet_ips": NET.candidates(CONFIG.get("internet_mode", True))[1] if self._is_local() else [],
                "permissions": dev.get("permissions",{}),
            })
        if p == "/api/notes":
            did = resolve_targets(perm="clipboard") if self._is_local() else [dev["device_id"]] if SECURITY.has_permission(dev,"clipboard") else []
            if len(did)!=1:return self._send_json({"ok":False,"error":"Select one phone with clipboard permission"},403)
            return self._send_json({"ok":True,**LEDGER.note(did[0])})
        if p == "/api/state":
            return self._send_json({"ok": True, **CONN.snapshot()})
        if p == "/api/phone/telemetry":
            if not self._is_local():
                return self._send_json({"ok": False, "error": "Local only"}, 403)
            with PHONE_TELEMETRY_LOCK:
                return self._send_json({"ok": True, "telemetry": dict(PHONE_TELEMETRY)})
        if p == "/api/tunnel/status":
            if not self._is_local():
                return self._send_json({"ok": False, "error": "Local only"}, 403)
            snap = TUNNEL_MGR.snapshot() if TUNNEL_MGR else {"tailscale": detect_tailscale(), "cloudflared_installed": False, "tunnel_status": "stopped", "tunnel_url": ""}
            return self._send_json({"ok": True, **snap, "input_udp_port": int(CONFIG.get("input_udp_port", CONFIG["port"] + 1)), "input_events": INPUT_ENGINE.events_processed})
        if p == "/api/diagnostics":
            return self._send_json({
                "ok": True,
                "app_version": VERSION,
                "platform": sys.platform,
                "uptime_sec": int(time.time() - START_TIME),
                "tray_active": bool(TRAY_REF and TRAY_REF[0].active),
                "interfaces": enumerate_interfaces(),
                "connection": CONN.snapshot(),
                "discovery_runs": CONN.discovery_runs,
                "last_discovery_targets": CONN.last_discovery_count,
                "reconnect_failures": CONN.reconnect_failures,
                "paired_count": len(SECURITY.list_devices()),
                "active_peers": connected_phones(),
                "stats": dict(STATS),
                "log_path": str(LOG_PATH),
            })
        if p == "/api/qr.svg":
            if not self._is_local():
                return self._send_bytes(b"Local only", "text/plain", 403)
            mode = q.get("mode", "app")
            target = f"http://{active_ip()}:{CONFIG['port']}/m" if mode == "web" else build_pair_uri()
            return self._send_bytes(qr_gen.qr_to_svg(target, fg="#0b0e17", bg="#ffffff").encode("utf-8"), "image/svg+xml; charset=utf-8")
        if p == "/api/devices":
            if not self._is_local():
                return self._send_json({"ok": True, "device": dev})
            return self._send_json({"ok": True, "devices": SECURITY.list_devices(), "online": connected_phones()})
        if p == "/api/system":
            if not SECURITY.has_permission(dev,"media_power"): return self._send_json({"ok":False,"error":"Media permission disabled"},403)
            return self._send_json({"ok": True, **get_system_status()})
        if p == "/api/files":
            if not SECURITY.has_permission(dev, "files"):
                return self._send_json({"ok": False, "error": "File permission disabled for this device"}, 403)
            ff, tf = list_files("from_phone"), list_files("to_phone")
            if not self._is_local():
                did=dev["device_id"]
                ff_names=LEDGER.visible_names("from_phone",did); tf_names=LEDGER.visible_names("to_phone",did)
                ff=[x for x in ff if x["name"] in ff_names]
                tf=[x for x in tf if x["name"] in tf_names]
            else:
                for f in tf:
                    item=LEDGER.lookup("to_phone", f["name"])
                    f["delivery"]=item["recipients"] if item else []
            return self._send_json({"ok": True, "from_phone": ff, "to_phone": tf, "drop_dir": CONFIG["drop_dir"] if self._is_local() else ""})
        if p == "/api/transfers/pending":
            if not SECURITY.has_permission(dev, "files") or not CONN.allow_transfers():
                return self._send_json({"ok":False,"error":"Transfers paused or denied"},423)
            items=[i for i in LEDGER.pending(dev["device_id"]) if self._safe_drop_file("to_phone",i["filename"])]
            return self._send_json({"ok":True,"items":items})
        if p.startswith("/api/download/"):
            if not SECURITY.has_permission(dev, "files"):
                return self._send_bytes(b"Forbidden", "text/plain", 403)
            if not self._is_local() and not CONN.allow_transfers():
                return self._send_bytes(b"Transfers paused", "text/plain", 423)
            rest = p[14:].split("/", 1)
            fp = self._safe_drop_file(rest[0], rest[1]) if len(rest) == 2 else None
            if fp and not self._is_local() and not LEDGER.allowed(rest[0], fp.name, dev["device_id"]):
                return self._send_bytes(b"Not assigned to this device", "text/plain",403)
            return self._stream_file(fp, q.get("inline") != "1") if fp else self._send_bytes(b"Not found", "text/plain", 404)
        if p == "/api/clipboard":
            if not SECURITY.has_permission(dev, "clipboard"):
                return self._send_json({"ok": False, "error": "Clipboard permission disabled"}, 403)
            with STATE_LOCK:
                hist = list(CLIP_HISTORY)
            cur = get_system_clipboard()
            if not self._is_local():
                did=dev["device_id"]
                hist=[x for x in hist if (x.get("origin_id")==did or did in x.get("target_ids",[]))]
                cur=next((x["text"] for x in hist if x.get("source")=="pc" and did in x.get("target_ids",[])), "")
            is_s, rsn = detect_sensitive(cur)
            if is_s and not self._is_local() and CONFIG.get("block_sensitive_sync", False):
                cur = ""
            return self._send_json({"ok": True, "current": cur, "sensitive": is_s, "sensitive_reason": rsn, "history": hist})
        if p == "/api/phone/notifications":
            if not self._is_local():
                return self._send_json({"ok": False, "error": "Local desktop only"}, 403)
            with PHONE_NOTIFICATIONS_LOCK:
                items = list(PHONE_NOTIFICATIONS)
            return self._send_json({"ok": True, "items": items})
        if p == "/api/adb/status":
            if not self._is_local():
                return self._send_json({"ok": False, "error": "Local desktop only"}, 403)
            return self._send_json({"ok": True, **adb_status()})
        if p == "/api/events":
            remote = not self._is_local()
            if remote and not CONN.is_accepting_traffic():
                return self._send_json({"ok": False, "error": f"Host is {CONN.snapshot()['state']}", "state": CONN.snapshot()["state"]}, 503)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            client = {
                "q": queue.Queue(maxsize=80),
                "remote": remote,
                "device_id": dev.get("device_id", ""),
                "name": (q.get("device") or dev.get("device_name") or "Device")[:40],
                "kind": q.get("kind", "android" if remote else "desktop")[:16],
                "permissions": dev.get("permissions", {}),
                "expires_at": dev.get("expires_at",0),
                "ip": self.client_address[0],
                "since": time.time(),
            }
            with SSE_LOCK:
                SSE_CLIENTS.append(client)
            if remote:
                phones = connected_phones()
                CONN.set_peer_count(len(phones))
                broadcast("presence", {"phones": phones}, local_only=True)
                log(f"Peer connected: {client['name']} ({client['ip']})")
            try:
                hello = {"ok": True, "host": CONFIG["device_name"], "host_id": CONFIG["host_id"], "state": CONN.snapshot()}
                self.wfile.write(f"event: hello\ndata: {json.dumps(hello)}\n\n".encode("utf-8"))
                self.wfile.flush()
                while not STOP_EVENT.is_set():
                    if remote and (not CONN.is_accepting_traffic() or (dev.get("expires_at") and dev["expires_at"] <= time.time())):
                        break
                    try:
                        msg = client["q"].get(timeout=12)
                        if msg is None:
                            self.wfile.write(f"event: disconnect\ndata: {json.dumps(CONN.snapshot())}\n\n".encode("utf-8"))
                            self.wfile.flush()
                            break
                        self.wfile.write(msg.encode("utf-8"))
                        self.wfile.flush()
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
            finally:
                with SSE_LOCK:
                    if client in SSE_CLIENTS:
                        SSE_CLIENTS.remove(client)
                if remote:
                    phones = connected_phones()
                    CONN.set_peer_count(len(phones))
                    broadcast("presence", {"phones": phones}, local_only=True)
                    log(f"Peer disconnected: {client['name']} ({client['ip']})")
            return
        self._send_json({"ok": False, "error": "Not found"}, 404)

    # -------------------- POST --------------------
    def do_POST(self):
        global _ADB_SUSPENDED
        p, q = self._parsed().path, self._query()

        # Pairing code -> per-device bearer token exchange (v3 + backward-compat /api/auth)
        if p in ("/api/pair/exchange", "/api/auth"):
            if not CONN.is_accepting_traffic(): return self._send_json({"ok":False,"error":"Host paused; resume on PC first"},423)
            b = self._read_json()
            if b.get("host_id") and b["host_id"]!=CONFIG["host_id"]:
                return self._send_json({"ok":False,"error":"QR belongs to another computer"},409)
            code = str(b.get("code") or b.get("token") or "").strip()
            dname = str(b.get("device_name") or ("Mobile Web" if p == "/api/auth" else "Android Device")).strip()
            dplat = str(b.get("platform") or "android").strip()
            did = b.get("device_id")
            ok, res = SECURITY.exchange_pair_code(
                code=code, device_name=dname, platform=dplat,
                client_ip=self.client_address[0], device_id=did,
                allow_legacy=bool(CONFIG.get("allow_legacy_v2_token", False)),
            )
            if not ok:
                return self._send_json({"ok": False, "error": res["error"]}, res.get("status", 401))
            log(f"Paired device: {dname} ({res['device_id']}) from {self.client_address[0]}")
            broadcast("devices", {"devices": SECURITY.list_devices()}, local_only=True)
            broadcast("pair_rotated", SECURITY.get_pair_code(), local_only=True)
            notify_desktop("Device Paired", f"{dname} is now connected.")
            extra = {"Set-Cookie": f"gb_token={res['token']}; Path=/; HttpOnly; SameSite=Lax; Max-Age=7776000"}
            return self._send_json({
                "ok": True,
                "host_id": CONFIG["host_id"],
                "device_name": CONFIG["device_name"],
                "platform": "windows" if IS_WIN else ("macos" if IS_MAC else sys.platform),
                "all_ips": get_lan_ips(),
                **res,
            }, 200, extra)

        dev = self._auth_device()
        if not dev:
            return self._send_json({"ok": False, "error": "Unauthorized"}, 401)

        if not self._is_local():
            allowed={"/api/upload","/api/clipboard","/api/phone/notify","/api/files/ack","/api/media","/api/volume","/api/brightness","/api/power","/api/touchpad","/api/ping_device","/api/state/low_power","/api/phone/telemetry","/api/handoff","/api/notes","/api/share/text"}
            if p not in allowed: return self._send_json({"ok":False,"error":"Desktop only"},403)
            if not CONN.is_accepting_traffic() and p!="/api/files/ack": return self._send_json({"ok":False,"error":"Host is paused"},423)
        if p == "/api/pair/rotate":
            if not self._is_local():
                return self._send_json({"ok": False, "error": "Local only"}, 403)
            b = self._read_json()
            custom = re.sub(r"[^0-9A-Za-z-]", "", str(b.get("code", "")))[:12] or None
            pc = SECURITY.rotate_pair_code(custom=custom if (custom and len(custom) >= 6) else None, profile=str(b.get("profile") or ""))
            return self._send_json({"ok": True, **pc, "uri": build_pair_uri()})

        if p == "/api/notes":
            did = resolve_targets(perm="clipboard") if self._is_local() else [dev["device_id"]] if SECURITY.has_permission(dev,"clipboard") else []
            if len(did)!=1:return self._send_json({"ok":False,"error":"Select one phone with clipboard permission"},403)
            b=self._read_json()
            try: rev=int(b.get("revision",-1))
            except (ValueError,TypeError):return self._send_json({"ok":False,"error":"Invalid revision"},400)
            ok,item=LEDGER.save_note(did[0],str(b.get("text",""))[:20000],rev)
            return self._send_json({"ok":ok,**item,**({} if ok else {"error":"Note changed on another device. Copy your edits, load latest, then merge."})},200 if ok else 409)
        if p == "/api/share/text":
            if self._is_local() or not SECURITY.has_permission(dev,"files") or not CONN.allow_transfers():
                return self._send_json({"ok":False,"error":"File transfers disabled"},403)
            txt=str(self._read_json().get("text","")).strip()[:100000]
            if not txt:return self._send_json({"ok":False,"error":"No text"},400)
            if CONFIG.get("block_sensitive_sync",True) and detect_sensitive(txt)[0]:
                return self._send_json({"ok":False,"error":"Sensitive text blocked"},403)
            with FILE_LOCK:
                fp=unique_path(get_dirs()[0],"Shared link.txt" if txt.startswith(("https://","http://")) else "Shared text.txt")
                fp.write_text(txt,encoding="utf-8")
                LEDGER.record("from_phone",fp.name,dev["device_id"],fp.stat().st_size)
            event=LEDGER.event(LEDGER.lookup("from_phone",fp.name))
            broadcast("files",event,local_only=True)
            notify_desktop("Shared from "+dev["device_name"],fp.name)
            return self._send_json({"ok":True,"filename":fp.name})
        if p == "/api/devices/target":
            if not self._is_local(): return self._send_json({"ok":False,"error":"Local only"},403)
            did=str(self._read_json().get("device_id",""))
            if did and did!="all" and not any(d["device_id"]==did and d["permissions"].get("files") for d in SECURITY.list_devices()):
                return self._send_json({"ok":False,"error":"Choose an eligible paired phone"},400)
            with CONFIG_LOCK:
                CONFIG["send_target"]=did
                save_config(CONFIG)
            return self._send_json({"ok":True,"target":did})
        if p == "/api/files/assign":
            if not self._is_local(): return self._send_json({"ok":False,"error":"Local only"},403)
            b=self._read_json()
            fp=self._safe_drop_file("to_phone",str(b.get("name","")))
            targets=resolve_targets(str(b.get("target") or CONFIG.get("send_target","")))
            if not fp or not targets: return self._send_json({"ok":False,"error":"File missing or no phone selected"},409)
            # Copy existing file to a new unique name so an earlier delivery's identity stays intact.
            with FILE_LOCK:
                dest=unique_path(fp.parent,fp.name)
                shutil.copyfile(fp,dest)
                publish_outgoing(dest,targets)
            return self._send_json({"ok":True,"filename":dest.name})
        if p == "/api/files/ack":
            if self._is_local() or not SECURITY.has_permission(dev,"files"):
                return self._send_json({"ok":False,"error":"File permission required"},403)
            tid=str(self._read_json().get("transfer_id",""))
            ok=LEDGER.ack(dev["device_id"],tid)
            if ok: broadcast("delivery",{"transfer_id":tid,"device":dev["device_name"],"via":"app"},local_only=True)
            return self._send_json({"ok":ok},200 if ok else 404)

        # Trusted device permissions & revocation
        if p == "/api/devices/permissions":
            if not self._is_local():
                return self._send_json({"ok": False, "error": "Local only"}, 403)
            b = self._read_json()
            perms = SECURITY.update_permissions(str(b.get("device_id", "")), b.get("permissions", {}))
            if perms is None:
                return self._send_json({"ok": False, "error": "Device not found"}, 404)
            with SSE_LOCK:
                for c in SSE_CLIENTS:
                    if c.get("device_id") == b.get("device_id"):
                        c["permissions"] = dict(perms)
                        while not c["q"].empty():
                            try: c["q"].get_nowait()
                            except queue.Empty: break
                        try: c["q"].put_nowait(None)
                        except queue.Full: pass
            broadcast("devices", {"devices": SECURITY.list_devices()}, local_only=True)
            return self._send_json({"ok": True, "permissions": perms})

        if p == "/api/devices/revoke":
            if not self._is_local():
                return self._send_json({"ok": False, "error": "Local only"}, 403)
            did = str(self._read_json().get("device_id", ""))
            if not SECURITY.revoke_device(did):
                return self._send_json({"ok": False, "error": "Device not found"}, 404)
            LEDGER.revoke(did)
            with SSE_LOCK:
                for c in list(SSE_CLIENTS):
                    if c.get("device_id") == did:
                        while not c["q"].empty():
                            try: c["q"].get_nowait()
                            except queue.Empty: break
                        try:
                            c["q"].put_nowait(None)
                        except queue.Full:
                            pass
            broadcast("devices", {"devices": SECURITY.list_devices()}, local_only=True)
            log(f"Revoked device: {did}")
            return self._send_json({"ok": True})

        # Connection State Machine endpoints
        if p == "/api/state/pause":
            b = self._read_json()
            mins = max(0, min(1440, int(b.get("minutes", 0))))
            snap = CONN.pause(minutes=mins, reason=str(b.get("reason", ""))[:80])
            log(f"Connection paused ({mins}m)")
            return self._send_json({"ok": True, **snap})
        if p == "/api/state/resume":
            snap = CONN.resume()
            log("Connection resumed")
            return self._send_json({"ok": True, **snap})
        if p == "/api/state/disconnect":
            snap = CONN.disconnect()
            log("Connection disconnected immediately")
            return self._send_json({"ok": True, **snap})
        if p == "/api/state/sleep":
            enabled = bool(self._read_json().get("enabled", True))
            snap = CONN.sleep_standby(enabled)
            return self._send_json({"ok": True, **snap})
        if p == "/api/state/channels":
            b = self._read_json()
            snap = CONN.set_channels(
                clipboard=b.get("pause_clipboard"),
                transfers=b.get("pause_transfers"),
                notifications=b.get("pause_notifications"),
                low_power=b.get("low_power"),
            )
            return self._send_json({"ok": True, **snap})

        # Phone -> desktop NotificationListenerService (Android user-opt-in).
        if p == "/api/phone/notify":
            if not SECURITY.has_permission(dev, "notifications") or not CONN.allow_notifications():
                return self._send_json({"ok": False, "error": "Notifications disabled or paused"}, 403)
            if not self._is_local() and dev.get("platform", "android") != "android":
                return self._send_json({"ok": False, "error": "Android device required"}, 403)
            b = self._read_json()
            if not isinstance(b, dict):
                return self._send_json({"ok": False, "error": "Expected notification object"}, 400)
            def clean(value, limit):
                return re.sub(r"[\x00-\x1f\x7f]", " ", str(value or ""))[:limit].strip()
            app = clean(b.get("app"), 80) or "Android"
            show = bool(b.get("preview", False))
            title = clean(b.get("title"), 160) if show else ""
            body = clean(b.get("text"), 300) if show else ""
            privacy = bool(CONFIG.get("notification_privacy", False))
            otp_opt_in = bool(CONFIG.get("otp_forwarding", False))
            detected_otp = extract_otp(title, body) if (show and otp_opt_in) else ""
            is_sensitive = bool(detected_otp) or bool(b.get("sensitive", False))
            if privacy:
                display_title = app
                display_body = "New notification (Privacy Mode)"
            else:
                display_title = title
                display_body = body
            event = {
                "app": app,
                "package": clean(b.get("package"), 160),
                "key": clean(b.get("key") or b.get("event_id"), 180),
                "title": display_title if show else "",
                "text": display_body if show else "",
                "category": clean(b.get("category"), 40),
                "at": int(time.time()),
                "device": clean(dev.get("device_name", "Android"), 60),
                "device_id": dev.get("device_id", ""),
                "preview": show and not privacy,
                "can_reply": bool(b.get("can_reply", False)),
                "otp": detected_otp,
                "sensitive": is_sensitive,
                "bubble": bool(CONFIG.get("notification_bubble", True)),
            }
            # Sensitive / OTP notifications are excluded from persistent history by default
            if not is_sensitive:
                with PHONE_NOTIFICATIONS_LOCK:
                    PHONE_NOTIFICATIONS.appendleft(event)
            broadcast("phone_notification", event, local_only=True)
            short = (display_title + (" — " + display_body if display_body else "")).strip() if (show and not privacy) else "Notification received (preview hidden)"
            if detected_otp and CONFIG.get("otp_auto_copy", False):
                set_system_clipboard(detected_otp, origin_id="otp_auto")
                def _wipe_otp(code=detected_otp):
                    time.sleep(60)
                    if get_system_clipboard().strip() == code:
                        set_system_clipboard("", origin_id="otp_wipe")
                threading.Thread(target=_wipe_otp, daemon=True).start()
            notify_desktop(display_title or app, short[:200], otp=detected_otp, can_reply=bool(b.get("can_reply", False)), app_name=app)
            return self._send_json({"ok": True, "otp_detected": bool(detected_otp)})

        # Stream to unique temp file, atomic rename, then durable delivery ledger.
        if p == "/api/upload":
            if not SECURITY.has_permission(dev, "files"):
                return self._send_json({"ok":False,"error":"File permission disabled"},403)
            if not self._is_local() and not CONN.allow_transfers():
                return self._send_json({"ok":False,"error":"Transfers paused"},423)
            direction = "to_phone" if self._is_local() else "from_phone"
            requested=self.headers.get("X-Direction") or q.get("dir")
            if requested and requested!=direction:
                return self._send_json({"ok":False,"error":"Invalid upload direction"},403)
            targets=resolve_targets(self.headers.get("X-Target-Device")) if direction=="to_phone" else []
            if direction=="to_phone" and not targets:
                return self._send_json({"ok":False,"error":"Choose a paired phone in Send to first"},409)
            fname=safe_filename(self.headers.get("X-Filename") or q.get("name") or "file.bin")[:180]
            is_chunked="chunked" in self.headers.get("Transfer-Encoding","").lower()
            try: length=int(self.headers.get("Content-Length",-1))
            except ValueError: return self._send_json({"ok":False,"error":"Invalid length"},400)
            if not is_chunked and length<0:return self._send_json({"ok":False,"error":"Missing file length"},411)
            limit=50*1024**3
            if length>limit:return self._send_json({"ok":False,"error":"Maximum file size is 50 GB"},413)
            folder=get_dirs()[0 if direction=="from_phone" else 1]
            part=folder/("."+uuid.uuid4().hex+".gbpart")
            final_path=None
            try:
                written=0
                with open(part,"xb") as f:
                    if is_chunked:
                        while True:
                            sz=self.rfile.readline(128)
                            if not sz or not sz.endswith(b"\r\n"):raise ConnectionError("Interrupted chunk header")
                            chunk=int(sz.strip().split(b";",1)[0],16)
                            if chunk<0 or written+chunk>limit:raise ValueError("File too large")
                            if chunk==0:
                                while True:
                                    trailer=self.rfile.readline(1024)
                                    if trailer in (b"\r\n",b""):break
                                break
                            remain=chunk
                            while remain:
                                data=self.rfile.read(min(1024*1024,remain))
                                if not data:raise ConnectionError("Upload interrupted")
                                f.write(data); remain-=len(data); written+=len(data)
                            if self.rfile.read(2)!=b"\r\n":raise ConnectionError("Malformed chunk")
                    else:
                        remain=length
                        while remain:
                            data=self.rfile.read(min(1024*1024,remain))
                            if not data:raise ConnectionError("Upload interrupted")
                            f.write(data); remain-=len(data); written+=len(data)
                with FILE_LOCK:
                    final_path=unique_path(folder,fname)
                    part.rename(final_path)
                    if direction=="from_phone":
                        tid=LEDGER.record(direction,final_path.name,dev["device_id"],written)
                    else:
                        tid=LEDGER.record(direction,final_path.name,CONFIG["host_id"],written,targets)
            except (OSError,ValueError,sqlite3.Error) as e:
                part.unlink(missing_ok=True)
                if final_path: final_path.unlink(missing_ok=True)
                self.close_connection=True
                return self._send_json({"ok":False,"error":"Transfer interrupted or storage unavailable. Retry the file."},500)
            with STATE_LOCK:
                STATS["recv_files" if direction=="from_phone" else "sent_files"]+=1
                STATS["recv_bytes" if direction=="from_phone" else "sent_bytes"]+=written
            event=LEDGER.event(LEDGER.lookup(direction,final_path.name))
            event.update(size_fmt=human_size(written),stats=dict(STATS))
            if direction=="from_phone":
                broadcast("files",event,local_only=True)
                notify_desktop(f"Received from {dev.get('device_name','Phone')}",f"{final_path.name} ({human_size(written)})")
            elif CONN.allow_transfers():
                broadcast("files",event,require_perm="files",target_ids=targets)
            return self._send_json({"ok":True,"filename":final_path.name,"size":written,"transfer_id":tid,"recipients":len(targets),"queued_paused":not CONN.allow_transfers()})

        if p == "/api/files/delete":
            if not SECURITY.has_permission(dev, "files"):
                return self._send_json({"ok": False, "error": "Forbidden"}, 403)
            b = self._read_json()
            fp = self._safe_drop_file(b.get("direction", ""), b.get("name", ""))
            if not fp:
                return self._send_json({"ok": False, "error": "Not found"}, 404)
            fp.unlink(missing_ok=True)
            LEDGER.delete(b.get("direction",""),fp.name)
            broadcast("files", {"direction": b.get("direction", ""), "deleted": fp.name}, local_only=True)
            return self._send_json({"ok": True})

        if p == "/api/files/clear":
            if not self._is_local():
                return self._send_json({"ok": False, "error": "Local only"}, 403)
            d = self._read_json().get("direction", "from_phone")
            if d not in ("from_phone", "to_phone"):
                return self._send_json({"ok": False, "error": "Invalid"}, 400)
            target = get_dirs()[0 if d == "from_phone" else 1]
            removed=0
            for item in target.iterdir():
                if item.is_file() and not item.name.endswith(".gbpart"):
                    item.unlink(missing_ok=True); LEDGER.delete(d,item.name); removed+=1
            broadcast("files", {"direction": d, "cleared": removed}, require_perm="files")
            return self._send_json({"ok": True, "removed": removed})

        if p == "/api/files/reveal":
            if not self._is_local():
                return self._send_json({"ok": False, "error": "Local only"}, 403)
            b = self._read_json()
            fp = self._safe_drop_file(b.get("direction", ""), b.get("name", ""))
            if not fp:
                return self._send_json({"ok": False, "error": "Not found"}, 404)
            subprocess.Popen(["explorer", "/select,", str(fp)] if IS_WIN else ["open", "-R", str(fp)])
            return self._send_json({"ok": True})

        if p == "/api/files/push_adb":
            if not self._is_local():
                return self._send_json({"ok": False, "error": "Local only"}, 403)
            b = self._read_json(); fp = self._safe_drop_file(b.get("direction", "to_phone"), b.get("name", ""))
            return self._send_json({"ok": False, "error": "Not found"}, 404) if not fp else self._handle_adb_push(fp)

        if p == "/api/files/notify":
            if self._is_local():
                fn = self._read_json().get("filename", "")
                STATS["sent_files"] += 1
                fp=self._safe_drop_file("to_phone",fn)
                if not fp or not publish_outgoing(fp):return self._send_json({"ok":False,"error":"Choose an eligible recipient"},409)
            return self._send_json({"ok": True})

        # Two-Way Clipboard with deduplication, loop guard & sensitive exclusion
        if p == "/api/clipboard":
            if not SECURITY.has_permission(dev, "clipboard"):
                return self._send_json({"ok": False, "error": "Clipboard permission disabled"}, 403)
            b = self._read_json()
            src = "pc" if self._is_local() else "phone"
            if src == "phone" and not CONN.allow_clipboard():
                return self._send_json({"ok": False, "error": "Clipboard sync is paused on host"}, 423)
            text = str(b.get("text", ""))
            if not text.strip() and src == "pc":
                text = get_system_clipboard()
            if not text.strip():
                return self._send_json({"ok": False, "error": "Clipboard is empty"}, 400)
            origin_id = str(dev.get("device_id") or CONFIG["host_id"])
            event_id = b.get("event_id")
            force = bool(b.get("force", False))
            if not force and CLIP_GUARD.is_duplicate(text, origin_id=origin_id, event_id=str(event_id or "")):
                return self._send_json({"ok": True, "deduplicated": True, "hash": content_hash(text)})
            is_sens, reason = detect_sensitive(text, flagged_by_os=bool(b.get("sensitive", False)))
            if is_sens and CONFIG.get("block_sensitive_sync", True) and src == "phone":
                with STATE_LOCK:
                    STATS["sensitive_skipped_vault"] += 1
                return self._send_json({"ok": True, "blocked_sensitive": True, "reason": reason})

            set_system_clipboard(text, origin_id=origin_id, event_id=event_id)
            entry = add_history(text, source=src, origin_id=origin_id, auto=bool(b.get("auto", False)), sensitive=is_sens, sensitive_reason=reason, event_id=event_id)
            opened = False
            if src == "phone" and not is_sens and entry["kind"] == "link" and re.match(r"^https?://",text.strip(), re.I) and CONFIG.get("auto_open_links") and not b.get("auto", False):
                try:
                    os.startfile(text.strip()) if IS_WIN else subprocess.Popen(["open", text.strip()])
                    opened = True
                except Exception:
                    pass
            if src == "phone":
                preview = "Sensitive item copied (not saved to history)" if is_sens else text.strip()[:90]
                notify_desktop("Link Opened" if opened else f"Clipboard · {dev.get('device_name', 'Phone')}", preview)
            adb_sent = False
            # ADB is a separate, explicit local tool. Never route phone messages through it.
            if src == "pc" and b.get("open_on_phone") and _ADB_CACHED_CONNECTED and not is_sens and len(SECURITY.list_devices())<=1:
                adb_sent = adb_push_clipboard(text, open_link=True)
            return self._send_json({"ok": True, "entry": entry, "opened_on_pc": opened, "adb_sent": adb_sent, "sensitive": is_sens})

        if p in ("/api/clipboard/pin", "/api/clipboard/favorite"):
            field = "pinned" if p.endswith("/pin") else "favorite"
            cid = str(self._read_json().get("id", ""))
            with STATE_LOCK:
                for it in CLIP_HISTORY:
                    if it["id"] == cid:
                        it[field] = not it.get(field, False)
                        break
                CLIP_HISTORY[:] = [x for x in CLIP_HISTORY if x.get("pinned")] + [x for x in CLIP_HISTORY if not x.get("pinned")]
            save_vault()
            broadcast("clipboard_refresh", {})
            return self._send_json({"ok": True})

        if p == "/api/clipboard/delete":
            cid = str(self._read_json().get("id", ""))
            with STATE_LOCK:
                CLIP_HISTORY[:] = [x for x in CLIP_HISTORY if x["id"] != cid]
            save_vault()
            broadcast("clipboard_refresh", {})
            return self._send_json({"ok": True})

        if p == "/api/clipboard/clear":
            with STATE_LOCK:
                CLIP_HISTORY[:] = [x for x in CLIP_HISTORY if x.get("pinned") or x.get("favorite")]
            save_vault()
            broadcast("clipboard_refresh", {})
            return self._send_json({"ok": True})

        # Media, Volume, Brightness, Power & Remote Input (permission-gated)
        if p == "/api/media":
            if not SECURITY.has_permission(dev, "media_power"):
                return self._send_json({"ok": False, "error": "Media permission disabled"}, 403)
            return self._send_json({"ok": media_action(str(self._read_json().get("action", "")))})
        if p == "/api/volume":
            if not SECURITY.has_permission(dev, "media_power"):
                return self._send_json({"ok": False, "error": "Media permission disabled"}, 403)
            lvl = max(0, min(100, int(self._read_json().get("level", 50))))
            ok = SYS_CTRL.set_volume(lvl)
            broadcast("sys_update", {"volume": lvl})
            return self._send_json({"ok": ok, "volume": lvl})
        if p == "/api/brightness":
            if not SECURITY.has_permission(dev, "media_power"):
                return self._send_json({"ok": False, "error": "Media permission disabled"}, 403)
            lvl = max(5, min(100, int(self._read_json().get("level", 70))))
            ok = SYS_CTRL.set_brightness(lvl)
            broadcast("sys_update", {"brightness": lvl})
            return self._send_json({"ok": ok, "brightness": lvl})
        if p == "/api/power":
            if not SECURITY.has_permission(dev, "media_power"):
                return self._send_json({"ok": False, "error": "Power permission disabled"}, 403)
            return self._send_json(power_action(str(self._read_json().get("action", "")), None if self._is_local() else dev["device_id"]))
        if p == "/api/phone/telemetry":
            b = self._read_json()
            did = dev.get("device_id", "")
            snap = {
                "device_id": did,
                "device_name": dev.get("device_name", "Android"),
                "battery": int(b.get("battery", -1)),
                "charging": bool(b.get("charging", False)),
                "wifi_rssi": int(b.get("wifi_rssi", 0)),
                "volume": int(b.get("volume", -1)),
                "bg_clip_ready": bool(b.get("bg_clip_ready", False)),
                "at": int(time.time()),
            }
            with PHONE_TELEMETRY_LOCK:
                PHONE_TELEMETRY[did] = snap
            broadcast("phone_telemetry", snap, local_only=True)
            return self._send_json({"ok": True})
        if p == "/api/phone/command":
            if not self._is_local():
                return self._send_json({"ok": False, "error": "Local only"}, 403)
            b = self._read_json()
            action = str(b.get("action", "")).strip()
            value = b.get("value")
            target_id = str(b.get("device_id", "")).strip() or None
            if not action:
                return self._send_json({"ok": False, "error": "Missing action"}, 400)
            targets = [target_id] if target_id else resolve_targets(perm="media_power")
            broadcast("phone_cmd", {"action": action, "value": value}, local_only=False, target_ids=targets)
            return self._send_json({"ok": True, "targets": len(targets)})
        if p == "/api/handoff":
            b = self._read_json()
            url = str(b.get("url", "")).strip()[:2048]
            if not re.match(r"^https?://", url, re.I):
                return self._send_json({"ok": False, "error": "Valid http/https URL required"}, 400)
            if self._is_local():
                targets = resolve_targets(perm="clipboard")
                broadcast("phone_cmd", {"action": "open_url", "value": url}, local_only=False, target_ids=targets)
                return self._send_json({"ok": True, "direction": "to_phone"})
            else:
                broadcast("handoff", {"url": url, "device": dev.get("device_name", "Phone"), "at": int(time.time())}, local_only=True)
                if b.get("open_now") and CONFIG.get("auto_open_links", False):
                    try:
                        os.startfile(url) if IS_WIN else subprocess.Popen(["open", url])
                    except Exception:
                        pass
                return self._send_json({"ok": True, "direction": "to_pc"})
        if p == "/api/adb/unlock_clipboard":
            if not self._is_local():
                return self._send_json({"ok": False, "error": "Local only"}, 403)
            st = adb_status(battery=False)
            if not st.get("connected"):
                return self._send_json({"ok": False, "error": "Connect your phone via USB or Wireless ADB first, then click Unlock Background Clipboard."})
            serial = st["devices"][0]["serial"]
            ok1, out1 = run_adb(["-s", serial, "shell", "pm", "grant", "com.glassbridge.app", "android.permission.READ_LOGS"], timeout=8)
            run_adb(["-s", serial, "shell", "appops", "set", "com.glassbridge.app", "SYSTEM_ALERT_WINDOW", "allow"], timeout=6)
            run_adb(["-s", serial, "shell", "appops", "set", "com.glassbridge.app", "READ_CLIPBOARD", "allow"], timeout=6)
            if ok1:
                broadcast("phone_cmd", {"action": "restart_bg_clip"}, local_only=False)
                return self._send_json({"ok": True, "message": "Instant Background Clipboard unlocked on your phone! Copies now beam to your laptop automatically without opening the app."})
            return self._send_json({"ok": False, "error": out1 or "Could not grant READ_LOGS. Ensure USB Debugging (Security Settings) is enabled on Realme/Samsung."})
        if p == "/api/ui/island":
            if not self._is_local():
                return self._send_json({"ok": False, "error": "Local only"}, 403)
            b = self._read_json()
            if "position" in b:
                CONFIG["island_position"] = str(b["position"])
            if "enabled" in b:
                CONFIG["island_enabled"] = bool(b["enabled"])
            save_config(CONFIG)
            if SHELL_ISLAND:
                try:
                    SHELL_ISLAND(b)
                except Exception:
                    pass
            return self._send_json({"ok": True, "enabled": CONFIG.get("island_enabled", True), "position": CONFIG.get("island_position", "top_center")})
        if p == "/api/ui/resize":
            if not self._is_local():
                return self._send_json({"ok": False, "error": "Local only"}, 403)
            b = self._read_json()
            sz = str(b.get("size", "medium"))
            w, h = WINDOW_SIZES.get(sz, (1080, 700))
            with CONFIG_LOCK:
                CONFIG["window_size"] = sz
                save_config(CONFIG)
            if SHELL_RESIZE:
                try: SHELL_RESIZE(w, h)
                except Exception: pass
            elif IS_WIN:
                resize_window(w, h)
            return self._send_json({"ok": True, "size": sz, "width": w, "height": h})
        if p == "/api/phone/reply":
            if not self._is_local():
                return self._send_json({"ok": False, "error": "Local only"}, 403)
            b = self._read_json()
            key = str(b.get("key", "")).strip()[:180]
            text = str(b.get("text", "")).strip()[:2000]
            target_id = str(b.get("device_id", "")).strip() or None
            if not key or not text:
                return self._send_json({"ok": False, "error": "Missing key or reply text"}, 400)
            targets = [target_id] if target_id else resolve_targets(perm="notifications")
            broadcast("notif_reply", {"key": key, "text": text}, local_only=False, target_ids=targets)
            return self._send_json({"ok": True})
        if p == "/api/phone/dismiss":
            if not self._is_local():
                return self._send_json({"ok": False, "error": "Local only"}, 403)
            b = self._read_json()
            key = str(b.get("key", "")).strip()[:180]
            target_id = str(b.get("device_id", "")).strip() or None
            if not key:
                return self._send_json({"ok": False, "error": "Missing notification key"}, 400)
            with PHONE_NOTIFICATIONS_LOCK:
                kept = [n for n in PHONE_NOTIFICATIONS if n.get("key") != key]
                PHONE_NOTIFICATIONS.clear()
                PHONE_NOTIFICATIONS.extend(kept)
            targets = [target_id] if target_id else resolve_targets(perm="notifications")
            broadcast("notif_dismiss", {"key": key}, local_only=False, target_ids=targets)
            return self._send_json({"ok": True})
        if p == "/api/ui/glass":
            if not self._is_local():
                return self._send_json({"ok": False, "error": "Local only"}, 403)
            b = self._read_json()
            if "glass_mode" in b:
                CONFIG["glass_mode"] = str(b["glass_mode"])
            if "glass_opacity" in b:
                CONFIG["glass_opacity"] = max(0.35, min(1.0, float(b["glass_opacity"])))
            if "glass_blur" in b:
                CONFIG["glass_blur"] = max(4, min(48, int(b["glass_blur"])))
            if "iridescent_rim" in b:
                CONFIG["iridescent_rim"] = bool(b["iridescent_rim"])
            if "theme_preset" in b:
                CONFIG["theme_preset"] = str(b["theme_preset"])
            save_config(CONFIG)
            is_dark = CONFIG.get("theme", "obsidian") != "arctic" and CONFIG.get("theme_preset", "spatial_prism") != "frosted_light"
            if SHELL_GLASS:
                try:
                    SHELL_GLASS(CONFIG["glass_mode"], is_dark, CONFIG["glass_opacity"])
                except Exception:
                    pass
            elif IS_WIN:
                apply_window_glass(0, mode=CONFIG["glass_mode"], dark=is_dark, opacity=CONFIG["glass_opacity"])
            return self._send_json({"ok": True, "glass_mode": CONFIG["glass_mode"], "glass_opacity": CONFIG["glass_opacity"], "theme_preset": CONFIG["theme_preset"]})
        if p == "/api/state/low_power":
            b = self._read_json()
            enabled = bool(b.get("enabled", not CONN.low_power))
            CONN.set_low_power(enabled)
            CONFIG["low_power"] = enabled
            save_config(CONFIG)
            broadcast("low_power", {"enabled": enabled}, local_only=False)
            return self._send_json({"ok": True, "low_power": enabled})
        if p == "/api/tunnel/start":
            if not self._is_local():
                return self._send_json({"ok": False, "error": "Local only"}, 403)
            return self._send_json(TUNNEL_MGR.start() if TUNNEL_MGR else {"ok": False, "error": "Tunnel manager not ready"})
        if p == "/api/tunnel/stop":
            if not self._is_local():
                return self._send_json({"ok": False, "error": "Local only"}, 403)
            return self._send_json(TUNNEL_MGR.stop() if TUNNEL_MGR else {"ok": True})
        if p == "/api/touchpad":
            if not SECURITY.has_permission(dev, "remote_input"):
                return self._send_json({"ok": False, "error": "Remote input permission disabled"}, 403)
            return self._send_json({"ok": touchpad_action(self._read_json())})
        if p=="/api/ui/shortcut":
            if not self._is_local():return self._send_json({"ok":False,"error":"Local only"},403)
            ok=create_shortcut()
            return self._send_json({"ok":ok,"message":"Desktop shortcut created" if ok else "Could not create shortcut"})
        if p == "/api/ui/dock":
            if not self._is_local():
                return self._send_json({"ok": False, "error": "Local only"}, 403)
            b = self._read_json()
            action = str(b.get("action", "show"))
            if "position" in b:
                CONFIG["dock_position"] = str(b["position"])
                save_config(CONFIG)
            if SHELL_DOCK:
                try:
                    SHELL_DOCK(action, b)
                    return self._send_json({"ok": True})
                except Exception:
                    pass
            return self._send_json({"ok": True, "note": "Dock active in native WebView shell"})
        if p == "/api/ui/open":
            if self._is_local():
                b = self._read_json()
                open_desktop_window(b.get("size"), b.get("view"))
            return self._send_json({"ok": True})
        if p == "/api/ping_device":
            target = "phone" if self._is_local() else "pc"
            broadcast("ping", {"target": target, "from": CONFIG["device_name"]}, local_only=(target=="pc"), target_ids=resolve_targets())
            if target == "pc":
                notify_desktop("GlassBridge Ping", f"{dev.get('device_name', 'Your phone')} is pinging this computer!")
                if IS_WIN and CONFIG.get("sound_effects", True):
                    import winsound
                    threading.Thread(target=lambda: (winsound.Beep(880, 120), winsound.Beep(1320, 200)), daemon=True).start()
            return self._send_json({"ok": True})

        if p == "/api/folder/browse":
            if not self._is_local():
                return self._send_json({"ok": False, "error": "Local only"}, 403)
            chosen = pick_folder_dialog(CONFIG["drop_dir"])
            if not chosen:
                return self._send_json({"ok": False, "cancelled": True})
            Path(chosen).mkdir(parents=True, exist_ok=True)
            with CONFIG_LOCK:
                CONFIG["drop_dir"] = chosen
                save_config(CONFIG)
            get_dirs()
            broadcast("files", {"direction": "from_phone"}, local_only=True)
            return self._send_json({"ok": True, "drop_dir": chosen})

        # ADB endpoints (local UI only!)
        if p.startswith("/api/adb/"):
            if not self._is_local():
                return self._send_json({"ok": False, "error": "ADB controls are local-only"}, 403)
            b = self._read_json()
            if p not in ("/api/adb/disconnect", "/api/adb/stop_mirror") and not CONN.is_accepting_traffic():
                return self._send_json({"ok": False, "error": "Resume GlassBridge first."})
            if p == "/api/adb/pair":
                ip = _phone_ip(b.get("ip"))
                port = _phone_port(b.get("pair_port"))
                code = str(b.get("code", "")).strip()
                if not ip or not port or not re.fullmatch(r"[0-9]{6}", code):
                    return self._send_json({"ok": False, "error": "Enter phone IPv4, pairing port and the current six-digit Android pairing code."}, 400)
                return self._send_json(adb_pair_wireless(ip, port, code))
            if p == "/api/adb/discover":
                ip = _phone_ip(b.get("ip"))
                if b.get("ip") and not ip:
                    return self._send_json({"ok": False, "error": "Enter a valid phone IPv4 address or leave blank."}, 400)
                return self._send_json(adb_discover_wireless(ip))
            if p == "/api/adb/connect":
                ip = _phone_ip(b.get("ip") or CONFIG.get("phone_ip", ""))
                port = _phone_port(b.get("port"))
                if not ip or not port:
                    return self._send_json({"ok": False, "error": "Enter IP and connection port from Wireless debugging (not pairing port)."}, 400)
                if port == 5555 and not b.get("legacy_confirmed"):
                    return self._send_json({"ok": False, "error": "Port 5555 is legacy USB TCP mode. Use the modern wireless debugging port, or confirm legacy mode."}, 400)
                return self._send_json(adb_connect_wireless(ip, port, "legacy" if port == 5555 else "tls"))
            if p == "/api/adb/tcpip":
                ip = _phone_ip(b.get("ip"))
                if not ip or not b.get("legacy_confirmed"):
                    return self._send_json({"ok": False, "error": "Enter the phone IP and confirm trusted-network legacy mode."}, 400)
                return self._send_json(adb_usb_to_wifi(ip))
            if p == "/api/adb/disconnect":
                ok, out = adb_disconnect()
                return self._send_json({"ok": ok, "output": out})
            if p == "/api/adb/usb":
                _ADB_SUSPENDED = False
                st = adb_status(battery=False)
                return self._send_json({"ok": st["connected"], "output": "ADB ready over " + st["transport"] if st["connected"] else "", "error": st.get("error") or "Connect and authorize your phone first."})
            if p == "/api/adb/stop_mirror":
                stop_mirror()
                return self._send_json({"ok": True, "message": "Mirror stopped."})
            if p == "/api/adb/mirror":
                return self._send_json(launch_scrcpy(str(b.get("mode", "ghost")), str(b.get("quality", "balanced"))))
            if p == "/api/adb/screenshot":
                st, adb = adb_status(), find_bin("adb")
                if not adb or not st["connected"]:
                    return self._send_json({"ok": False, "error": "Connect phone via ADB first"})
                fname = f"Phone_Shot_{time.strftime('%Y%m%d_%H%M%S')}.png"
                dest = get_dirs()[0] / fname
                try:
                    data = subprocess.check_output([adb, "-s", st["devices"][0]["serial"], "exec-out", "screencap", "-p"], timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                    dest.write_bytes(data)
                    broadcast("files", {"direction": "from_phone", "filename": fname, "size": len(data)}, local_only=True)
                    return self._send_json({"ok": True, "filename": fname})
                except Exception as e:
                    return self._send_json({"ok": False, "error": str(e)})
            if p == "/api/adb/launch":
                pkg = re.sub(r"[^a-zA-Z0-9._]", "", str(b.get("package", "")))
                st = adb_status()
                if not pkg or not st["connected"]:
                    return self._send_json({"ok": False, "error": "Connect phone via ADB first"})
                ok, out = run_adb(["-s", st["devices"][0]["serial"], "shell", f"monkey -p {shlex.quote(pkg)} -c android.intent.category.LAUNCHER 1"], timeout=6)
                return self._send_json({"ok": ok, "output": out})

        if p == "/api/config":
            b = self._read_json()
            bool_keys = (
                "auto_clip_sync", "block_sensitive_sync", "auto_adb_push", "adb_notify_phone",
                "auto_open_links", "auto_reveal_files", "tray_notifications", "sound_effects",
                "lan_discovery", "global_hotkeys", "persist_clipboard", "auto_adb_reconnect",
                "remote_input_enabled", "allow_legacy_v2_token", "internet_mode", "otp_forwarding", "notification_bubble", "notification_silent", "notification_privacy", "low_power", "dock_enabled", "iridescent_rim", "island_enabled", "otp_auto_copy",
            )
            with CONFIG_LOCK:
                for k in bool_keys:
                    if k in b:
                        CONFIG[k] = bool(b[k])
                        if k == "auto_adb_reconnect" and CONFIG[k]:
                            _ADB_SUSPENDED = False
                if b.get("theme") in THEMES:
                    CONFIG["theme"] = b["theme"]
                if b.get("accent") in ACCENTS:
                    CONFIG["accent"] = b["accent"]
                if "glass_blur" in b:
                    CONFIG["glass_blur"] = max(8, min(44, int(b["glass_blur"])))
                if b.get("window_size") in WINDOW_SIZES:
                    CONFIG["window_size"] = b["window_size"]
                if self._is_local():
                    if "drop_dir" in b and str(b["drop_dir"]).strip():
                        cand = Path(str(b["drop_dir"]).strip()).expanduser()
                        cand.mkdir(parents=True, exist_ok=True)
                        CONFIG["drop_dir"] = str(cand)
                    if "preferred_ip" in b:
                        CONFIG["preferred_ip"] = str(b["preferred_ip"]).strip()
                    if "phone_ip" in b:
                        CONFIG["phone_ip"] = str(b["phone_ip"]).strip()
                    if "phone_port" in b:
                        CONFIG["phone_port"] = max(1, min(65535, int(b["phone_port"])))
                    if "device_name" in b and str(b["device_name"]).strip():
                        CONFIG["device_name"] = str(b["device_name"]).strip()[:36]
                    if "start_with_windows" in b and set_startup(bool(b["start_with_windows"])):
                        CONFIG["start_with_windows"] = bool(b["start_with_windows"])
                    if b.get("clear_legacy_token"):
                        CONFIG["legacy_token"] = ""
                        CONFIG["allow_legacy_v2_token"] = False
                        SECURITY.clear_legacy_token()
                save_config(CONFIG)
            get_dirs()
            if "persist_clipboard" in b:
                save_vault()
            pub = self._public_config()
            broadcast("config", pub)
            return self._send_json({"ok": True, "config": pub})

        if p == "/api/shutdown":
            if not self._is_local():
                return self._send_json({"ok": False, "error": "Local only"}, 403)
            self._send_json({"ok": True})
            threading.Thread(target=shutdown_server, daemon=True).start()
            return

        self._send_json({"ok": False, "error": "Not found"}, 404)

    def _handle_adb_push(self, fp: Path):
        ok, msg = adb_push_file(fp)
        return self._send_json({"ok": ok, "message": msg if ok else "", "error": "" if ok else msg})


def shutdown_server() -> None:
    time.sleep(0.10)
    STOP_EVENT.set()
    _disconnect_remote_peers()
    try: SYS_CTRL.close()
    except Exception: pass
    if UDP_INPUT:
        try: UDP_INPUT.stop()
        except Exception: pass
    if TUNNEL_MGR:
        try: TUNNEL_MGR.stop()
        except Exception: pass
    if TRAY_REF:
        try: TRAY_REF[0].stop()
        except Exception: pass
    if SERVER_REF:
        try: SERVER_REF[0].shutdown()
        except Exception: pass
    if SHELL_QUIT:
        try: SHELL_QUIT()
        except Exception: pass
    PID_PATH.unlink(missing_ok=True)
    log("GlassBridge V6 stopped cleanly.")
    if os.environ.get("GB_NO_TRAY") != "1":
        threading.Timer(0.30, lambda: os._exit(0)).start()


def _state_timer_loop() -> None:
    while not STOP_EVENT.is_set():
        time.sleep(1.0)
        CONN.tick()


def _tray_status() -> dict:
    snap = CONN.snapshot()
    st = snap["state"]
    if st == "CONNECTED":
        phones = connected_phones()
        lbl = f"Connected ({phones[0]['name']})" if phones else "Connected"
    elif st == "PAUSED" and snap["pause_remaining_sec"] > 0:
        lbl = f"Paused ({max(1, snap['pause_remaining_sec'] // 60)}m left)"
    else:
        lbl = st.title()
    return {"state": st, "label": lbl, "auto_clip": CONFIG.get("auto_clip_sync", True)}


def _dock_launch(action=""):
    args=[sys.executable,"--dock"] if FROZEN else [sys.executable,str(BASE_DIR/"launcher.py"),"--dock"]
    if action: args.append("--"+action)
    return subprocess.Popen(args,cwd=str(BASE_DIR),creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)


def main() -> None:
    global UDP_INPUT, TUNNEL_MGR
    port = int(os.environ.get("GB_PORT", CONFIG["port"]))
    in_udp_port = int(os.environ.get("GB_INPUT_PORT", CONFIG.get("input_udp_port", port + 2)))
    CONFIG["input_udp_port"] = in_udp_port
    TUNNEL_MGR = QuickTunnelManager(port)
    UDP_INPUT = UdpInputServer(
        in_udp_port,
        INPUT_ENGINE,
        auth_token_fn=lambda tok: SECURITY.authenticate_token(tok),
        allow_fn=lambda d: SECURITY.has_permission(d, "remote_input") and CONN.is_accepting_traffic(),
    )
    UDP_INPUT.start()
    CONFIG["port"] = port
    os.environ["GB_PORT"] = str(port)
    udp_port = int(os.environ.get("GB_UDP_PORT", DISCOVERY_PORT))
    no_tray = os.environ.get("GB_NO_TRAY") == "1"

    mutex = None
    if IS_WIN and not no_tray:
        mutex = acquire_single_instance()
        if mutex is None:
            # Already running — just open/focus window of existing instance and exit
            try:
                req = urllib.request.Request(f"http://127.0.0.1:{port}/api/ui/open", data=b"{}", headers={"Content-Type": "application/json"}, method="POST")
                urllib.request.urlopen(req, timeout=1.5)
            except Exception:
                pass
            return

    get_dirs()
    load_vault()
    PID_PATH.write_text(str(os.getpid()), encoding="utf-8")
    log(f"Starting GlassBridge {VERSION} on port {port} (UDP {udp_port}), ip={active_ip()}")

    def _build_beacon(ip_for_iface: str, all_ips: list[str]) -> dict:
        return {
            "type": "glassbridge_host",
            "version": 3,
            "app_version": VERSION,
            "id": CONFIG["host_id"],
            "name": CONFIG["device_name"],
            "platform": "windows" if IS_WIN else ("macos" if IS_MAC else sys.platform),
            "ip": ip_for_iface,
            "ips": all_ips[:4],
            "port": port,
            "state": CONN.snapshot()["state"],
        }

    def _on_disc_tick(targets: int) -> None:
        CONN.discovery_runs += 1
        CONN.last_discovery_count = targets

    threading.Thread(target=run_discovery_loop, args=(STOP_EVENT, udp_port, lambda: bool(CONFIG.get("lan_discovery", True)), CONN.beacon_interval, _build_beacon, _on_disc_tick), daemon=True).start()
    threading.Thread(target=clipboard_watcher_loop, daemon=True).start()
    threading.Thread(target=_state_timer_loop, daemon=True).start()
    threading.Thread(target=hotkey_loop, daemon=True).start()
    threading.Thread(target=adb_status, daemon=True).start()
    threading.Thread(target=_adb_reconnect_loop, daemon=True).start()

    if IS_WIN and not no_tray:
        def _dock_command(action: str):
            try:
                proc=_dock_launch(action)
                DOCK_REF.append(proc)
                DOCK_REF[:]=[p for p in DOCK_REF if p.poll() is None]
            except OSError as e: log(f"Dock error: {e}")

        tray_cbs = {
            "dock_command": _dock_command,
            "get_status": _tray_status,
            "open_ui": lambda sz, vw: open_desktop_window(sz, vw),
            "send_file_dialog": pick_and_queue_files_win,
            "sync_clip": lambda: (t := get_system_clipboard().strip()) and add_history(t, source="pc", origin_id=CONFIG["host_id"]),
            "ghost_mirror": lambda: launch_scrcpy("ghost"),
            "screenshot": lambda: power_action("screenshot"),
            "open_folder": lambda: power_action("open_folder"),
            "pause": lambda m: CONN.pause(m),
            "resume": lambda: CONN.resume(),
            "disconnect": lambda: CONN.disconnect(),
            "toggle_auto_clip": lambda: (CONFIG.update({"auto_clip_sync": not CONFIG.get("auto_clip_sync", True)}), save_config(CONFIG), broadcast("config", {"auto_clip_sync": CONFIG["auto_clip_sync"]})),
            "quit": shutdown_server,
        }
        tray = WindowsTray(UI_DIR / "icons" / "app_tray.ico", tray_cbs, log_fn=log)
        if tray.start():
            TRAY_REF.append(tray)
        else:
            log("Warning: WindowsTray failed to register icon.")

    ThreadingHTTPServer.allow_reuse_address = True
    ThreadingHTTPServer.daemon_threads = True
    server = ThreadingHTTPServer(("0.0.0.0", port), GlassHandler)
    SERVER_REF.append(server)

    if False:
        try:
            DOCK_REF.append(_dock_launch())
            log("Hover dock started (Windows)")
        except Exception as e:
            log(f"Hover dock unavailable: {e}")

    if IS_MAC and not no_tray:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        if not launch_menubar_blocking(port):
            log("macOS rumps not installed — running headless server (pip3 install rumps for native menu bar).")
            while not STOP_EVENT.is_set():
                time.sleep(0.5)
    else:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass

    STOP_EVENT.set()
    server.server_close()
    if TRAY_REF:
        TRAY_REF[0].stop()
    if _PS_PROC and _PS_PROC.poll() is None:
        _PS_PROC.kill()
    PID_PATH.unlink(missing_ok=True)
    if mutex and IS_WIN and mutex is not True:
        ctypes.windll.kernel32.CloseHandle(mutex)


import urllib.request  # noqa: E402

if __name__ == "__main__":
    main()
