"""GlassBridge V6 Native OS Notifications (Windows 11 Action Center Toasts + macOS) & OTP Helper.

- Uses Windows WinRT ToastNotificationManager XML via hidden PowerShell (CREATE_NO_WINDOW) so it works
  out-of-the-box in frozen PyInstaller EXEs with zero extra native wheels.
- Supports app title, sender, message body, Copy OTP action (opt-in), and Privacy/Silent modes.
- OTP codes are NEVER written to disk history by default.
"""
from __future__ import annotations

import re
import subprocess
import sys
import threading
import xml.sax.saxutils as xml_esc
from pathlib import Path

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

_OTP_PATTERNS = [
    re.compile(r"(?:otp|code|verification|verify|pin|passcode|login|auth|security)[^0-9]{0,24}\b(\d{4,8})\b", re.I),
    re.compile(r"\b(\d{4,8})\b[^0-9]{0,24}(?:is your|verification|otp|code|pin|one[- ]time)", re.I),
    re.compile(r"\b(\d{3}-\d{3})\b"),
]


def extract_otp(title: str, text: str) -> str:
    """Returns detected OTP string or empty string if none found."""
    combined = f"{title} {text}".strip()
    if not combined:
        return ""
    for pat in _OTP_PATTERNS:
        m = pat.search(combined)
        if m:
            return m.group(1).replace("-", "")
    return ""


def send_native_toast(
    app_name: str,
    title: str,
    body: str,
    *,
    otp: str = "",
    can_reply: bool = False,
    silent: bool = False,
    icon_path: Path | None = None,
    port: int = 8765,
) -> None:
    """Dispatch an authentic OS notification banner (Windows Action Center or macOS Notification Center)."""
    if IS_WIN:
        threading.Thread(
            target=_win_toast_worker,
            args=(app_name, title, body, otp, can_reply, silent, icon_path, port),
            daemon=True,
        ).start()
    elif IS_MAC:
        threading.Thread(
            target=_mac_notify_worker,
            args=(app_name, title, body, silent),
            daemon=True,
        ).start()


def _win_toast_worker(
    app_name: str,
    title: str,
    body: str,
    otp: str,
    can_reply: bool,
    silent: bool,
    icon_path: Path | None,
    port: int,
) -> None:
    header = xml_esc.escape(f"{app_name} · {title}" if title and title.lower() != app_name.lower() else (app_name or "GlassBridge"))
    msg = xml_esc.escape(body or title or "New notification")
    icon_xml = ""
    if icon_path and icon_path.exists():
        uri = icon_path.resolve().as_uri()
        icon_xml = f'<image placement="appLogoOverride" hint-crop="circle" src="{xml_esc.escape(uri)}"/>'
    audio_xml = '<audio silent="true"/>' if silent else ""
    actions = []
    if otp:
        actions.append(
            f'<action content="Copy OTP ({xml_esc.escape(otp)})" arguments="http://127.0.0.1:{port}/?copy_otp={xml_esc.escape(otp)}" activationType="protocol"/>'
        )
    if can_reply:
        actions.append(
            f'<action content="Reply in GlassBridge" arguments="http://127.0.0.1:{port}/?view=notifications" activationType="protocol"/>'
        )
    actions_xml = f"<actions>{''.join(actions)}</actions>" if actions else ""
    toast_xml = (
        f'<toast><visual><binding template="ToastGeneric">'
        f"{icon_xml}<text>{header}</text><text>{msg}</text>"
        f"</binding></visual>{audio_xml}{actions_xml}</toast>"
    )
    ps_script = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null;"
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null;"
        f"$xml = New-Object Windows.Data.Xml.Dom.XmlDocument;"
        f"$xml.LoadXml(@'\n{toast_xml}\n'@);"
        "$toast = [Windows.UI.Notifications.ToastNotification]::new($xml);"
        "$notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('GlassBridge');"
        "$notifier.Show($toast);"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", ps_script],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
            timeout=6,
            check=False,
        )
    except Exception:
        pass


def _mac_notify_worker(app_name: str, title: str, body: str, silent: bool) -> None:
    t = (app_name or "GlassBridge").replace('"', '\\"')
    sub = (title or "").replace('"', '\\"')
    m = (body or title or "Notification").replace('"', '\\"')
    sound = "" if silent else ' sound name "Glass"'
    script = f'display notification "{m}" with title "{t}" subtitle "{sub}"{sound}'
    try:
        subprocess.run(["osascript", "-e", script], timeout=4, check=False)
    except Exception:
        pass
