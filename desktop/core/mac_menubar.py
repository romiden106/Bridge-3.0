"""Optional native macOS menu-bar companion (requires `pip3 install rumps`)."""

import sys
import urllib.request
import json
from pathlib import Path

PLIST_PATH = Path.home() / "Library" / "LaunchAgents" / "com.glassbridge.agent.plist"


def set_launch_at_login(enabled: bool, server_path: Path) -> bool:
    if sys.platform != "darwin":
        return False
    try:
        if not enabled:
            PLIST_PATH.unlink(missing_ok=True)
            return True
        PLIST_PATH.parent.mkdir(parents=True, exist_ok=True)
        plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.glassbridge.agent</string>
  <key>ProgramArguments</key>
  <array>
    <string>{sys.executable}</string>
    <string>{server_path}</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><false/>
</dict>
</plist>
"""
        PLIST_PATH.write_text(plist, encoding="utf-8")
        return True
    except Exception:
        return False


def launch_menubar_blocking(port: int = 8765) -> bool:
    """Runs native macOS menu bar on main thread if `rumps` is installed; returns False otherwise."""
    if sys.platform != "darwin":
        return False
    try:
        import rumps  # type: ignore
    except ImportError:
        return False

    base = f"http://127.0.0.1:{port}"

    def post(path: str, payload: dict | None = None):
        try:
            req = urllib.request.Request(
                base + path,
                data=json.dumps(payload or {}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            urllib.request.urlopen(req, timeout=2).read()
        except Exception:
            pass

    app = rumps.App("GlassBridge", title="⇄", quit_button=None)
    pause_menu = rumps.MenuItem("Pause")
    pause_menu.add(rumps.MenuItem("15 minutes", callback=lambda _: post("/api/state/pause", {"minutes": 15})))
    pause_menu.add(rumps.MenuItem("30 minutes", callback=lambda _: post("/api/state/pause", {"minutes": 30})))
    pause_menu.add(rumps.MenuItem("1 hour", callback=lambda _: post("/api/state/pause", {"minutes": 60})))
    pause_menu.add(rumps.MenuItem("Until I resume", callback=lambda _: post("/api/state/pause", {"minutes": 0})))

    app.menu = [
        rumps.MenuItem("Open GlassBridge", callback=lambda _: post("/api/ui/open", {})),
        rumps.MenuItem("Sync Clipboard Now", callback=lambda _: post("/api/clipboard", {"text": "", "push_adb": True})),
        rumps.MenuItem("Open Save Folder", callback=lambda _: post("/api/power", {"action": "open_folder"})),
        None,
        pause_menu,
        rumps.MenuItem("Resume Connection", callback=lambda _: post("/api/state/resume", {})),
        rumps.MenuItem("Disconnect Immediately", callback=lambda _: post("/api/state/disconnect", {})),
        None,
        rumps.MenuItem("Quit GlassBridge", callback=lambda _: (post("/api/shutdown", {}), rumps.quit_application())),
    ]
    app.run()
    return True
