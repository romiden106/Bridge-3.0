"""GlassBridge V6 Cross-Network Manager (Tailscale Auto-Detect + Optional Cloudflare Quick Tunnel).

Enables connecting from anywhere over mobile internet (Studio PC <-> Galaxy S24 Ultra, or Laptop away from home)
while NEVER exposing unauthenticated endpoints (every remote request still requires Bearer device token or
one-time 6-digit pairing code).
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import threading
import time

IS_WIN = sys.platform == "win32"
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if IS_WIN else 0


def detect_tailscale() -> dict:
    """Detects installed/running Tailscale and returns its 100.x.y.z IP & MagicDNS name."""
    bin_path = shutil.which("tailscale") or (
        r"C:\Program Files\Tailscale\tailscale.exe" if IS_WIN else "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
    )
    try:
        r = subprocess.run(
            [bin_path, "status", "--json"],
            capture_output=True,
            text=True,
            timeout=3,
            creationflags=_CREATE_NO_WINDOW,
        )
        if r.returncode == 0 and r.stdout.strip():
            data = json.loads(r.stdout)
            self_node = data.get("Self") or {}
            ips = [ip for ip in (self_node.get("TailscaleIPs") or []) if ":" not in ip]
            return {
                "installed": True,
                "running": data.get("BackendState") == "Running",
                "ip": ips[0] if ips else "",
                "dns": str(self_node.get("DNSName", "")).rstrip("."),
                "peers": len(data.get("Peer") or {}),
            }
    except Exception:
        pass
    return {"installed": False, "running": False, "ip": "", "dns": "", "peers": 0}


class QuickTunnelManager:
    """Optional zero-port-forward HTTPS tunnel via cloudflared for away-from-home pairing."""

    def __init__(self, port: int):
        self.port = port
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self.url: str = ""
        self.status: str = "stopped"
        self.error: str = ""

    def snapshot(self) -> dict:
        with self._lock:
            ts = detect_tailscale()
            return {
                "tailscale": ts,
                "cloudflared_installed": bool(shutil.which("cloudflared")),
                "tunnel_status": self.status,
                "tunnel_url": self.url,
                "tunnel_error": self.error,
            }

    def start(self) -> dict:
        with self._lock:
            if self._proc and self._proc.poll() is None and self.url:
                return {"ok": True, "url": self.url, "status": "running"}
            cf = shutil.which("cloudflared")
            if not cf:
                self.status = "unavailable"
                self.error = "cloudflared not found. Install Tailscale (recommended) or cloudflared for internet relay."
                return {"ok": False, "error": self.error}
            self.status = "starting"
            self.error = ""
            self.url = ""
            try:
                self._proc = subprocess.Popen(
                    [cf, "tunnel", "--url", f"http://127.0.0.1:{self.port}", "--no-autoupdate"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    creationflags=_CREATE_NO_WINDOW,
                )
            except Exception as exc:
                self.status = "error"
                self.error = str(exc)
                return {"ok": False, "error": self.error}
            threading.Thread(target=self._watch_output, args=(self._proc,), daemon=True).start()
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            with self._lock:
                if self.url:
                    return {"ok": True, "url": self.url, "status": "running"}
                if self.status == "error":
                    return {"ok": False, "error": self.error}
            time.sleep(0.2)
        return {"ok": False, "error": "Timed out waiting for tunnel URL"}

    def _watch_output(self, proc: subprocess.Popen) -> None:
        pat = re.compile(r"(https://[a-zA-Z0-9\-]+\.trycloudflare\.com)")
        if not proc.stdout:
            return
        for line in proc.stdout:
            m = pat.search(line)
            if m:
                with self._lock:
                    self.url = m.group(1)
                    self.status = "running"
        with self._lock:
            if self._proc is proc:
                self.status = "stopped"
                self.url = ""

    def stop(self) -> dict:
        with self._lock:
            if self._proc and self._proc.poll() is None:
                try:
                    self._proc.terminate()
                except Exception:
                    pass
            self._proc = None
            self.url = ""
            self.status = "stopped"
            return {"ok": True, "status": "stopped"}
