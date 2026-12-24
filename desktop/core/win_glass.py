"""GlassBridge V6 Native Windows 11 HiDPI, Acrylic/Mica Glass, Resize & Overlay Positioning."""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import sys

IS_WIN = sys.platform == "win32"

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_SYSTEMBACKDROP_TYPE = 38
DWMWCP_ROUND = 2

BACKDROP_MAP = {
    "acrylic": 3,
    "mica": 2,
    "tabbed": 4,
    "solid": 1,
    "auto": 0,
}

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
LWA_ALPHA = 0x00000002
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
HWND_TOPMOST = -1


def enable_hidpi_awareness() -> None:
    """Enables Per-Monitor V2 DPI awareness on Windows 11 so fonts & UI never render blurry/480p."""
    if not IS_WIN:
        return
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass


def get_screen_size() -> tuple[int, int]:
    if not IS_WIN:
        return 1920, 1080
    try:
        u = ctypes.windll.user32
        return int(u.GetSystemMetrics(0)), int(u.GetSystemMetrics(1))
    except Exception:
        return 1920, 1080


def find_hwnd_by_title(title: str, exact: bool = True) -> int:
    if not IS_WIN:
        return 0
    user32 = ctypes.windll.user32
    if exact:
        try:
            h = int(user32.FindWindowW(None, title))
            if h:
                return h
        except Exception:
            pass
    found: list[int] = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def cb(hwnd, _lparam):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n > 0:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                if title.lower() in buf.value.lower():
                    found.append(int(hwnd))
        return True

    try:
        user32.EnumWindows(WNDENUMPROC(cb), 0)
    except Exception:
        pass
    return found[0] if found else 0


def apply_window_glass(hwnd: int = 0, mode: str = "acrylic", dark: bool = True, opacity: float = 0.94, tool_window: bool = False) -> bool:
    """Applies Windows 11 dark frame, rounded corners, backdrop, and see-through window opacity."""
    if not IS_WIN:
        return False
    h = hwnd or find_hwnd_by_title("GlassBridge V6", exact=False)
    if not h:
        return False
    try:
        dwmapi = ctypes.windll.dwmapi
        user32 = ctypes.windll.user32

        dark_val = ctypes.c_int(1 if dark else 0)
        dwmapi.DwmSetWindowAttribute(h, DWMWA_USE_IMMERSIVE_DARK_MODE, ctypes.byref(dark_val), ctypes.sizeof(dark_val))
        corner = ctypes.c_int(DWMWCP_ROUND)
        dwmapi.DwmSetWindowAttribute(h, DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.byref(corner), ctypes.sizeof(corner))
        btype = ctypes.c_int(BACKDROP_MAP.get(mode, 3))
        dwmapi.DwmSetWindowAttribute(h, DWMWA_SYSTEMBACKDROP_TYPE, ctypes.byref(btype), ctypes.sizeof(btype))

        ex = user32.GetWindowLongW(h, GWL_EXSTYLE)
        if tool_window:
            ex = (ex | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
        clamped = max(0.45, min(1.0, float(opacity)))
        if clamped < 0.995:
            ex |= WS_EX_LAYERED
            user32.SetWindowLongW(h, GWL_EXSTYLE, ex)
            user32.SetLayeredWindowAttributes(h, 0, int(round(clamped * 255)), LWA_ALPHA)
        else:
            user32.SetWindowLongW(h, GWL_EXSTYLE, ex)
            if ex & WS_EX_LAYERED:
                user32.SetLayeredWindowAttributes(h, 0, 255, LWA_ALPHA)
        return True
    except Exception:
        return False


def resize_window(width: int, height: int, hwnd: int = 0) -> bool:
    if not IS_WIN:
        return False
    h = hwnd or find_hwnd_by_title("GlassBridge V6", exact=False)
    if not h:
        return False
    try:
        ctypes.windll.user32.SetWindowPos(h, 0, 0, 0, int(width), int(height), SWP_NOMOVE | SWP_NOZORDER)
        return True
    except Exception:
        return False


def move_window(x: int, y: int, width: int, height: int, hwnd: int, topmost: bool = True) -> bool:
    if not IS_WIN or not hwnd:
        return False
    try:
        z = HWND_TOPMOST if topmost else 0
        flags = SWP_NOACTIVATE if topmost else SWP_NOZORDER
        ctypes.windll.user32.SetWindowPos(hwnd, z, int(x), int(y), int(width), int(height), flags)
        return True
    except Exception:
        return False
