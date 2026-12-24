"""Native in-process Windows System Tray icon using Win32 Shell_NotifyIconW (zero subprocesses)."""

import ctypes
import ctypes.wintypes as wt
import os
import sys
import threading
from pathlib import Path
from typing import Callable

IS_WIN = sys.platform == "win32"

WM_USER = 0x0400
WM_TRAYICON = WM_USER + 20
WM_DESTROY = 0x0002
WM_COMMAND = 0x0111
WM_CLOSE = 0x0010
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002

NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
NIF_INFO = 0x00000010
NIIF_NONE = 0x00000000

IMAGE_ICON = 1
LR_LOADFROMFILE = 0x00000010
LR_DEFAULTSIZE = 0x00000040
IDI_APPLICATION = 32512

MF_STRING = 0x0000
MF_GRAYED = 0x0001
MF_CHECKED = 0x0008
MF_POPUP = 0x0010
MF_SEPARATOR = 0x0800
TPM_RIGHTALIGN = 0x0008
TPM_BOTTOMALIGN = 0x0020
TPM_NONOTIFY = 0x0080
TPM_RETURNCMD = 0x0100

# Menu command IDs
ID_OPEN = 1001
ID_MINI = 1002
ID_SEND_FILE = 1003
ID_OPEN_CLIP = 1004
ID_SYNC_CLIP = 1005
ID_GHOST = 1006
ID_SHOT = 1007
ID_FOLDER = 1008
ID_PAUSE_15 = 1011
ID_PAUSE_30 = 1012
ID_PAUSE_60 = 1013
ID_PAUSE_INF = 1014
ID_RESUME = 1015
ID_DISCONNECT = 1016
ID_TOGGLE_CLIP = 1017
ID_SETTINGS = 1018
ID_SHOW_DOCK = 1020
ID_HIDE_DOCK = 1021
ID_DOCK_SETTINGS = 1022
ID_QUIT = 1099


def acquire_single_instance(name: str = "Local\\GlassBridgeV6_SingleInstance"):
    """Returns mutex handle if this is the first instance, or None if already running."""
    if not IS_WIN:
        return True
    k32 = ctypes.windll.kernel32
    k32.CreateMutexW.argtypes = [wt.LPVOID, wt.BOOL, wt.LPCWSTR]
    k32.CreateMutexW.restype = wt.HANDLE
    k32.GetLastError.restype = wt.DWORD
    handle = k32.CreateMutexW(None, False, name)
    if not handle:
        return True
    ERROR_ALREADY_EXISTS = 183
    if k32.GetLastError() == ERROR_ALREADY_EXISTS:
        k32.CloseHandle(handle)
        return None
    return handle


if IS_WIN:
    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wt.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wt.HINSTANCE),
            ("hIcon", wt.HICON),
            ("hCursor", wt.HANDLE),
            ("hbrBackground", wt.HANDLE),
            ("lpszMenuName", wt.LPCWSTR),
            ("lpszClassName", wt.LPCWSTR),
        ]

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wt.DWORD),
            ("Data2", wt.WORD),
            ("Data3", wt.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.DWORD),
            ("hWnd", wt.HWND),
            ("uID", wt.UINT),
            ("uFlags", wt.UINT),
            ("uCallbackMessage", wt.UINT),
            ("hIcon", wt.HICON),
            ("szTip", wt.WCHAR * 128),
            ("dwState", wt.DWORD),
            ("dwStateMask", wt.DWORD),
            ("szInfo", wt.WCHAR * 256),
            ("uTimeoutOrVersion", wt.UINT),
            ("szInfoTitle", wt.WCHAR * 64),
            ("dwInfoFlags", wt.DWORD),
            ("guidItem", GUID),
            ("hBalloonIcon", wt.HICON),
        ]


class WindowsTray:
    def __init__(self, icon_path: Path, callbacks: dict[str, Callable], log_fn: Callable[[str], None] | None = None):
        self.icon_path = icon_path
        self.cb = callbacks
        self.log = log_fn or (lambda m: None)
        self._hwnd = None
        self._hicon = None
        self._nid = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._added = False
        self._taskbar_msg = 0
        self._wndproc_ref = None  # prevent GC!

    @property
    def active(self) -> bool:
        return self._added

    def start(self) -> bool:
        if not IS_WIN:
            return False
        self._thread = threading.Thread(target=self._run, name="GlassBridgeWinTray", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=4.0)
        return self._added

    def _load_icon(self):
        u32 = ctypes.windll.user32
        u32.LoadImageW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT]
        u32.LoadImageW.restype = wt.HICON
        u32.LoadIconW.argtypes = [wt.HINSTANCE, wt.LPVOID]
        u32.LoadIconW.restype = wt.HICON
        if self.icon_path.is_file():
            # Request small tray icon dimensions explicitly for crisp DPI rendering
            h = u32.LoadImageW(None, str(self.icon_path), IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
            if not h:
                h = u32.LoadImageW(None, str(self.icon_path), IMAGE_ICON, 16, 16, LR_LOADFROMFILE | LR_DEFAULTSIZE)
            if h:
                self.log(f"Tray loaded icon: {self.icon_path.name}")
                return h
            self.log(f"Tray icon LoadImageW failed for {self.icon_path}; falling back to system icon.")
        return u32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))

    def _add_icon(self) -> bool:
        shell32 = ctypes.windll.shell32
        shell32.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
        shell32.Shell_NotifyIconW.restype = wt.BOOL
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self._hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAYICON
        nid.hIcon = self._hicon
        nid.szTip = self._tooltip_text()[:127]
        self._nid = nid
        ok = bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))
        self._added = ok
        self.log("Tray NIM_ADD ok" if ok else "Tray NIM_ADD FAILED")
        return ok

    def _tooltip_text(self) -> str:
        try:
            st = self.cb["get_status"]()
            return f"GlassBridge V6 - {st.get('label', 'Ready')}"
        except Exception:
            return "GlassBridge V6"

    def update_tooltip(self) -> None:
        if not IS_WIN or not self._added or not self._nid:
            return
        try:
            shell32 = ctypes.windll.shell32
            self._nid.uFlags = NIF_TIP
            self._nid.szTip = self._tooltip_text()[:127]
            shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self._nid))
        except Exception:
            pass

    def notify(self, title: str, message: str) -> None:
        if not IS_WIN or not self._added or not self._nid:
            return
        try:
            shell32 = ctypes.windll.shell32
            self._nid.uFlags = NIF_INFO
            self._nid.szInfoTitle = (title or "GlassBridge")[:63]
            self._nid.szInfo = (message or "")[:255]
            self._nid.dwInfoFlags = NIIF_NONE
            shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self._nid))
        except Exception:
            pass

    def stop(self) -> None:
        if not IS_WIN:
            return
        if self._hwnd:
            try:
                ctypes.windll.user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)
            except Exception:
                pass

    def _show_menu(self) -> None:
        u32 = ctypes.windll.user32
        u32.CreatePopupMenu.restype = wt.HMENU
        u32.AppendMenuW.argtypes = [wt.HMENU, wt.UINT, wt.WPARAM, wt.LPCWSTR]
        u32.TrackPopupMenu.argtypes = [wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, wt.LPVOID]
        u32.DestroyMenu.argtypes = [wt.HMENU]

        st = self.cb["get_status"]()
        state = st.get("state", "SEARCHING")
        label = st.get("label", state)
        auto_clip = bool(st.get("auto_clip", True))

        hmenu = u32.CreatePopupMenu()
        hpause = u32.CreatePopupMenu()

        u32.AppendMenuW(hmenu, MF_STRING | MF_GRAYED, 0, f"Status: {label}")
        u32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
        u32.AppendMenuW(hmenu, MF_STRING, ID_OPEN, "Open GlassBridge")
        u32.AppendMenuW(hmenu, MF_STRING, ID_MINI, "Mini Drop Bar")
        u32.AppendMenuW(hmenu, MF_STRING, ID_SHOW_DOCK, "Show Side Dock")
        u32.AppendMenuW(hmenu, MF_STRING, ID_HIDE_DOCK, "Hide Side Dock")
        u32.AppendMenuW(hmenu, MF_STRING, ID_DOCK_SETTINGS, "Side Dock Preferences")
        u32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
        u32.AppendMenuW(hmenu, MF_STRING, ID_SEND_FILE, "Send File to Phone...")
        u32.AppendMenuW(hmenu, MF_STRING, ID_OPEN_CLIP, "Open Clipboard Vault")
        u32.AppendMenuW(hmenu, MF_STRING, ID_SYNC_CLIP, "Sync Clipboard Now")
        u32.AppendMenuW(hmenu, MF_STRING, ID_GHOST, "Ghost Mirror (OLED Off)")
        u32.AppendMenuW(hmenu, MF_STRING, ID_SHOT, "Screenshot PC -> Phone")
        u32.AppendMenuW(hmenu, MF_STRING, ID_FOLDER, "Open Save Folder")
        u32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)

        u32.AppendMenuW(hpause, MF_STRING, ID_PAUSE_15, "Pause for 15 minutes")
        u32.AppendMenuW(hpause, MF_STRING, ID_PAUSE_30, "Pause for 30 minutes")
        u32.AppendMenuW(hpause, MF_STRING, ID_PAUSE_60, "Pause for 1 hour")
        u32.AppendMenuW(hpause, MF_STRING, ID_PAUSE_INF, "Pause until I resume")
        u32.AppendMenuW(hpause, MF_SEPARATOR, 0, None)
        u32.AppendMenuW(hpause, MF_STRING, ID_RESUME, "Resume Connection")

        if state in ("PAUSED", "DISCONNECTED"):
            u32.AppendMenuW(hmenu, MF_STRING, ID_RESUME, "Resume Connection")
        else:
            u32.AppendMenuW(hmenu, MF_POPUP, hpause, "Pause")
            u32.AppendMenuW(hmenu, MF_STRING, ID_DISCONNECT, "Disconnect Immediately")

        clip_flags = MF_STRING | (MF_CHECKED if auto_clip else 0)
        u32.AppendMenuW(hmenu, clip_flags, ID_TOGGLE_CLIP, "Auto Clipboard Sync")
        u32.AppendMenuW(hmenu, MF_STRING, ID_SETTINGS, "Settings")
        u32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
        u32.AppendMenuW(hmenu, MF_STRING, ID_QUIT, "Exit Completely")

        pt = wt.POINT()
        u32.GetCursorPos(ctypes.byref(pt))
        u32.SetForegroundWindow(self._hwnd)
        cmd = u32.TrackPopupMenu(hmenu, TPM_RIGHTALIGN | TPM_BOTTOMALIGN | TPM_NONOTIFY | TPM_RETURNCMD, pt.x, pt.y, 0, self._hwnd, None)
        u32.DestroyMenu(hpause)
        u32.DestroyMenu(hmenu)
        if cmd:
            threading.Thread(target=self._dispatch, args=(cmd,), daemon=True).start()

    def _dispatch(self, cmd: int) -> None:
        mapping = {
            ID_OPEN: lambda: self.cb["open_ui"](None, None),
            ID_MINI: lambda: self.cb["open_ui"]("mini", None),
            ID_SHOW_DOCK: lambda: self.cb["dock_command"]("show"),
            ID_HIDE_DOCK: lambda: self.cb["dock_command"]("hide"),
            ID_DOCK_SETTINGS: lambda: self.cb["dock_command"]("settings"),
            ID_SEND_FILE: lambda: self.cb["send_file_dialog"](),
            ID_OPEN_CLIP: lambda: self.cb["open_ui"](None, "clip"),
            ID_SYNC_CLIP: lambda: self.cb["sync_clip"](),
            ID_GHOST: lambda: self.cb["ghost_mirror"](),
            ID_SHOT: lambda: self.cb["screenshot"](),
            ID_FOLDER: lambda: self.cb["open_folder"](),
            ID_PAUSE_15: lambda: self.cb["pause"](15),
            ID_PAUSE_30: lambda: self.cb["pause"](30),
            ID_PAUSE_60: lambda: self.cb["pause"](60),
            ID_PAUSE_INF: lambda: self.cb["pause"](0),
            ID_RESUME: lambda: self.cb["resume"](),
            ID_DISCONNECT: lambda: self.cb["disconnect"](),
            ID_TOGGLE_CLIP: lambda: self.cb["toggle_auto_clip"](),
            ID_SETTINGS: lambda: self.cb["open_ui"](None, "settings"),
            ID_QUIT: lambda: self.cb["quit"](),
        }
        fn = mapping.get(cmd)
        if fn:
            try:
                fn()
            except Exception as e:
                self.log(f"Tray action error ({cmd}): {e}")

    def _run(self) -> None:
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        shell32 = ctypes.windll.shell32
        u32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        u32.DefWindowProcW.restype = LRESULT
        u32.RegisterWindowMessageW.argtypes = [wt.LPCWSTR]
        u32.RegisterWindowMessageW.restype = wt.UINT
        k32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
        k32.GetModuleHandleW.restype = wt.HINSTANCE

        self._taskbar_msg = u32.RegisterWindowMessageW("TaskbarCreated")

        def wndproc(hwnd, msg, wparam, lparam):
            if msg == WM_TRAYICON:
                ev = lparam & 0xFFFF
                if ev in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                    threading.Thread(target=self.cb["open_ui"], args=(None, None), daemon=True).start()
                    return 0
                if ev == WM_RBUTTONUP:
                    self._show_menu()
                    return 0
            elif msg == self._taskbar_msg and self._taskbar_msg:
                self._add_icon()
                return 0
            elif msg == WM_CLOSE:
                if self._nid:
                    shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid))
                    self._added = False
                u32.DestroyWindow(hwnd)
                return 0
            elif msg == WM_DESTROY:
                u32.PostQuitMessage(0)
                return 0
            return u32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._wndproc_ref = WNDPROC(wndproc)
        hinst = k32.GetModuleHandleW(None)
        cls_name = f"GlassBridgeTrayWnd_{os.getpid()}"
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.lpszClassName = cls_name
        u32.RegisterClassW(ctypes.byref(wc))

        self._hwnd = u32.CreateWindowExW(0, cls_name, "GlassBridgeTray", 0, 0, 0, 0, 0, None, None, hinst, None)
        self._hicon = self._load_icon()
        if self._hwnd:
            self._add_icon()
        self._ready.set()

        msg = wt.MSG()
        while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            u32.TranslateMessage(ctypes.byref(msg))
            u32.DispatchMessageW(ctypes.byref(msg))
