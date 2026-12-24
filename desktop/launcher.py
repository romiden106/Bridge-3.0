"""GlassBridge V6 Native Spatial Shell — 100% HiDPI WebView2 (Main App + Dynamic Island + Edge Dock).

ZERO Tkinter! ZERO CMD windows!
- Enables Per-Monitor V2 HiDPI awareness on Windows 11 before any window is created.
- Hosts 3 crisp GPU-rendered native windows in one lightweight process:
  1. Main Spatial Liquid Glass Window (minimize-to-tray on Close X; quit only via Quit/Tray)
  2. iPhone Dynamic Island / Floating Notification Stack (frameless, topmost, draggable anywhere)
  3. macOS-style Magnifying Edge Dock (frameless, topmost, slide-out on hover)
"""
from __future__ import annotations

import ctypes
import json
import os
import sys
import threading
import time
import urllib.parse
import urllib.request


def show_error(msg: str) -> None:
    if sys.platform == "win32":
        ctypes.windll.user32.MessageBoxW(None, str(msg), "GlassBridge V6", 0x10)
    else:
        print(msg, file=sys.stderr)


def main() -> None:
    from core.win_glass import (
        apply_window_glass,
        enable_hidpi_awareness,
        find_hwnd_by_title,
        get_screen_size,
        move_window,
        resize_window,
    )

    enable_hidpi_awareness()

    import server

    port = int(os.environ.get("GB_PORT", server.CONFIG["port"]))
    base = f"http://127.0.0.1:{port}"

    def request(path: str, post: bool = False):
        try:
            req = urllib.request.Request(
                base + path,
                data=b"{}" if post else None,
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=1.5) as r:
                return json.load(r)
        except Exception:
            return None

    if "--shortcut" in sys.argv:
        if not server.create_shortcut():
            show_error("Could not create the desktop shortcut.")
        return

    existing = request("/api/health")
    if existing:
        if not str(existing.get("app_version", "")).startswith("6."):
            show_error("An older GlassBridge version is running. Quit it from its tray icon first, then reopen V6.")
        elif "--stop" in sys.argv:
            request("/api/shutdown", True)
        elif "--background" not in sys.argv:
            request("/api/ui/open", True)
        return

    if "--stop" in sys.argv:
        return

    if "--headless" in sys.argv:
        os.environ["GB_NO_TRAY"] = "1"
        os.environ["GB_NO_DOCK"] = "1"
        server.main()
        return

    error: list[str] = []

    def serve() -> None:
        try:
            server.main()
        except Exception as exc:
            server.log(f"Startup failed: {exc}")
            error.append(str(exc))
            server.STOP_EVENT.set()

    threading.Thread(target=serve, daemon=True).start()
    end = time.monotonic() + 8
    while time.monotonic() < end and not server.STOP_EVENT.is_set():
        h = request("/api/health")
        if h and str(h.get("app_version", "")).startswith("6."):
            break
        time.sleep(0.1)
    else:
        show_error("GlassBridge V6 could not start. " + (error[0] if error else "Check port 8765 and logs."))
        return

    if sys.platform in ("win32", "darwin"):
        try:
            import webview

            WINDOW_SIZES = server.WINDOW_SIZES
            size = server.CONFIG.get("window_size", "medium")
            w, h = WINDOW_SIZES.get(size, (1080, 700))
            sw, sh = get_screen_size()

            win_title = "GlassBridge V6"
            island_title = "GlassBridge Dynamic Island"
            dock_title = "GlassBridge Edge Dock"

            quitting = threading.Event()
            hwnds = {"main": 0, "island": 0, "dock": 0}

            def make_url(sz=None, view=None):
                q = {"size": sz or server.CONFIG.get("window_size", "medium")}
                if view:
                    q["view"] = view
                return base + "/?" + urllib.parse.urlencode(q)

            class MainApi:
                def minimize_to_tray(self):
                    if server.TRAY_REF and getattr(server.TRAY_REF[0], "active", False):
                        main_win.hide()
                    else:
                        main_win.minimize()
                    return True

                def minimize_window(self):
                    main_win.minimize()
                    return True

                def quit_app(self):
                    quit_all()
                    return True

                def set_layout(self, layout: str):
                    nw, nh = WINDOW_SIZES.get(layout, (1080, 700))
                    server.CONFIG["window_size"] = layout
                    server.save_config(server.CONFIG)
                    try:
                        main_win.resize(nw, nh)
                    except Exception:
                        resize_window(nw, nh, hwnds["main"])
                    return {"ok": True, "w": nw, "h": nh}

                def set_glass(self, mode: str = "acrylic", dark: bool = True, opacity: float = 0.94):
                    if sys.platform == "win32":
                        hw = hwnds["main"] or find_hwnd_by_title(win_title)
                        if hw:
                            hwnds["main"] = hw
                        apply_window_glass(hw, mode=mode, dark=dark, opacity=opacity)
                    return True

            class IslandApi:
                def set_size(self, nw: int, nh: int):
                    try:
                        island_win.resize(int(nw), int(nh))
                    except Exception:
                        pass
                    return True

                def show_island(self):
                    try:
                        island_win.show()
                    except Exception:
                        pass
                    return True

                def hide_island(self):
                    try:
                        island_win.hide()
                    except Exception:
                        pass
                    return True

                def open_main(self, view: str = "alerts"):
                    reopen(None, view)
                    return True

            class DockApi:
                def set_expanded(self, expanded: bool):
                    side = server.CONFIG.get("dock_position", "right")
                    dw = 236 if expanded else 18
                    dh = 430
                    dx = (sw - dw - 6) if side == "right" else 6
                    dy = max(40, (sh - dh) // 2)
                    try:
                        if hwnds["dock"]:
                            move_window(dx, dy, dw, dh, hwnds["dock"], topmost=True)
                        else:
                            dock_win.resize(dw, dh)
                            dock_win.move(dx, dy)
                    except Exception:
                        pass
                    return True

                def open_main(self, view: str = "home"):
                    reopen(None, view)
                    return True

                def hide_dock(self):
                    try:
                        dock_win.hide()
                    except Exception:
                        pass
                    return True

            main_api = MainApi()
            island_api = IslandApi()
            dock_api = DockApi()

            main_kwargs = dict(
                width=w,
                height=h,
                min_size=(400, 100),
                background_color="#080b14",
                hidden="--background" in sys.argv,
                js_api=main_api,
            )
            if sys.platform == "darwin":
                main_kwargs["vibrancy"] = True
            main_win = webview.create_window(win_title, make_url(size), **main_kwargs)

            # iPhone Dynamic Island Overlay (Top-Center or Top-Right, Frameless, Always On Top, Draggable)
            pos = server.CONFIG.get("island_position", "top_center")
            iw, ih = 380, 152
            ix = (sw - iw) // 2 if pos == "top_center" else (sw - iw - 20)
            iy = 16
            island_win = webview.create_window(
                island_title,
                base + "/island",
                width=iw,
                height=ih,
                x=ix,
                y=iy,
                frameless=True,
                easy_drag=True,
                on_top=True,
                background_color="#080b14",
                hidden=True,
                js_api=island_api,
            )

            # macOS-Style Magnifying Edge Dock (Frameless, Always On Top, HiDPI WebView2)
            dside = server.CONFIG.get("dock_position", "right")
            dw, dh = 18, 430
            dx = (sw - dw - 6) if dside == "right" else 6
            dy = max(40, (sh - dh) // 2)
            dock_win = webview.create_window(
                dock_title,
                base + "/dock",
                width=dw,
                height=dh,
                x=dx,
                y=dy,
                frameless=True,
                easy_drag=False,
                on_top=True,
                background_color="#080b14",
                hidden=not bool(server.CONFIG.get("dock_enabled", True)),
                js_api=dock_api,
            )

            def style_all_windows():
                if sys.platform != "win32":
                    return
                for _ in range(30):
                    hm = find_hwnd_by_title(win_title)
                    if hm:
                        hwnds["main"] = hm
                        apply_window_glass(
                            hm,
                            mode=server.CONFIG.get("glass_mode", "acrylic"),
                            dark=server.CONFIG.get("theme", "obsidian") != "arctic",
                            opacity=float(server.CONFIG.get("glass_opacity", 0.94)),
                        )
                        break
                    time.sleep(0.12)
                for _ in range(20):
                    hi = find_hwnd_by_title(island_title)
                    if hi:
                        hwnds["island"] = hi
                        apply_window_glass(hi, mode="acrylic", dark=True, opacity=0.95, tool_window=True)
                        break
                    time.sleep(0.12)
                for _ in range(20):
                    hd = find_hwnd_by_title(dock_title)
                    if hd:
                        hwnds["dock"] = hd
                        apply_window_glass(hd, mode="acrylic", dark=True, opacity=0.93, tool_window=True)
                        break
                    time.sleep(0.12)

            def on_main_closing():
                if quitting.is_set():
                    return True
                if server.TRAY_REF and getattr(server.TRAY_REF[0], "active", False):
                    main_win.hide()
                    return False
                quit_all()
                return True

            def reopen(sz=None, view=None):
                try:
                    if sz and sz in WINDOW_SIZES:
                        nw, nh = WINDOW_SIZES[sz]
                        main_win.resize(nw, nh)
                    if sz or view:
                        main_win.load_url(make_url(sz, view))
                    main_win.show()
                    threading.Thread(target=style_all_windows, daemon=True).start()
                except Exception as exc:
                    server.log(f"Window open: {exc}")

            def handle_island_cmd(opts: dict):
                try:
                    if opts.get("enabled") is False:
                        island_win.hide()
                    elif opts.get("test") or opts.get("show"):
                        island_win.show()
                    if "position" in opts:
                        p = opts["position"]
                        nx = (sw - iw) // 2 if p == "top_center" else (sw - iw - 20)
                        island_win.move(nx, 16)
                except Exception:
                    pass

            def handle_dock_cmd(action: str, opts: dict):
                try:
                    if action == "hide":
                        dock_win.hide()
                    elif action in ("show", "settings"):
                        dock_win.show()
                        dock_api.set_expanded(True)
                except Exception:
                    pass

            def quit_all():
                quitting.set()
                threading.Thread(target=server.shutdown_server, daemon=True).start()
                for w_obj in (dock_win, island_win, main_win):
                    try:
                        w_obj.destroy()
                    except Exception:
                        pass

            main_win.events.closing += on_main_closing
            main_win.events.shown += lambda: threading.Thread(target=style_all_windows, daemon=True).start()

            server.SHELL_OPEN = reopen
            server.SHELL_QUIT = quit_all
            server.SHELL_GLASS = lambda m, d, o: main_api.set_glass(m, d, o)
            server.SHELL_RESIZE = lambda nw, nh: main_win.resize(nw, nh)
            server.SHELL_ISLAND = handle_island_cmd
            server.SHELL_DOCK = handle_dock_cmd

            webview.start(
                gui="edgechromium" if sys.platform == "win32" else None,
                private_mode=False,
                storage_path=str(server.BASE_DIR / "WebViewProfile"),
            )
            if not server.STOP_EVENT.is_set():
                server.shutdown_server()
            return
        except Exception as exc:
            server.log(f"Native WebView2 fallback: {exc}")
            server.SHELL_OPEN = None
            server.SHELL_QUIT = None

    if "--background" not in sys.argv:
        server.open_desktop_window()
    try:
        while not server.STOP_EVENT.is_set():
            time.sleep(0.3)
    except KeyboardInterrupt:
        server.shutdown_server()


if __name__ == "__main__":
    main()
