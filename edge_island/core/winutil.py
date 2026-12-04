"""Native Windows API helpers via ctypes (single-instance, window styles, DPI, paths)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from pathlib import Path
import sys
from typing import Optional

from edge_island.core.logger import get_logger

log = get_logger("winutil")

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)

ERROR_ALREADY_EXISTS = 183
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
WS_EX_NOACTIVATE = 0x08000000
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020

DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)


def get_app_dir() -> Path:
    """Return the root directory of Edge Island (source dir or frozen exe dir)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def enable_per_monitor_dpi() -> None:
    """Ensure Per-Monitor DPI Awareness v2 before creating QApplication."""
    try:
        fn = getattr(user32, "SetProcessDpiAwarenessContext", None)
        if fn is not None:
            fn.argtypes = [ctypes.c_void_p]
            fn.restype = wintypes.BOOL
            fn(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
    except Exception:
        log.debug("SetProcessDpiAwarenessContext unavailable or already set")


class SingleInstanceLock:
    """Named Win32 mutex ensuring only one Edge Island instance runs at a time."""

    def __init__(self, name: str = "Local\\EdgeIsland_SingleInstance_Mutex") -> None:
        self._name = name
        self._handle: Optional[wintypes.HANDLE] = None

    def acquire(self) -> bool:
        """Acquire mutex; returns False if another instance already holds it."""
        kernel32.CreateMutexW.argtypes = [
            ctypes.c_void_p,
            wintypes.BOOL,
            wintypes.LPCWSTR,
        ]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        handle = kernel32.CreateMutexW(None, False, self._name)
        err = ctypes.get_last_error()
        if not handle:
            log.warning("CreateMutexW failed with error %d", err)
            return True  # Do not block startup if mutex creation itself fails
        self._handle = handle
        if err == ERROR_ALREADY_EXISTS:
            return False
        return True

    def release(self) -> None:
        """Close the mutex handle."""
        if self._handle:
            kernel32.CloseHandle(self._handle)
            self._handle = None


def apply_tool_window_style(hwnd: int, no_activate: bool = False) -> None:
    """Hide window from taskbar and Alt-Tab using WS_EX_TOOLWINDOW."""
    if not hwnd:
        return
    try:
        is_64 = ctypes.sizeof(ctypes.c_void_p) == 8
        get_fn = user32.GetWindowLongPtrW if is_64 else user32.GetWindowLongW
        set_fn = user32.SetWindowLongPtrW if is_64 else user32.SetWindowLongW
        get_fn.argtypes = [wintypes.HWND, ctypes.c_int]
        get_fn.restype = ctypes.c_ssize_t
        set_fn.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        set_fn.restype = ctypes.c_ssize_t

        ex_style = get_fn(hwnd, GWL_EXSTYLE)
        ex_style = (ex_style | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
        if no_activate:
            ex_style |= WS_EX_NOACTIVATE
        else:
            ex_style &= ~WS_EX_NOACTIVATE
        set_fn(hwnd, GWL_EXSTYLE, ex_style)
        user32.SetWindowPos(
            hwnd,
            0,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        )
    except Exception:
        log.debug("Failed to apply WS_EX_TOOLWINDOW to hwnd=%s", hwnd, exc_info=True)


def get_cursor_pos() -> tuple[int, int]:
    """Return global cursor position in physical screen coordinates."""
    pt = wintypes.POINT()
    if user32.GetCursorPos(ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    return 0, 0


# QUNS_* constants from shellapi.h
QUNS_NOT_PRESENT = 1
QUNS_BUSY = 2
QUNS_RUNNING_D3D_FULL_SCREEN = 3
QUNS_PRESENTATION_MODE = 4
QUNS_ACCEPTS_NOTIFICATIONS = 5
QUNS_QUIET_TIME = 6
QUNS_APP = 7


def query_user_notification_state() -> int:
    """Call SHQueryUserNotificationState; returns QUNS_* integer (5 = normal)."""
    state = ctypes.c_int(QUNS_ACCEPTS_NOTIFICATIONS)
    try:
        fn = shell32.SHQueryUserNotificationState
        fn.argtypes = [ctypes.POINTER(ctypes.c_int)]
        fn.restype = ctypes.c_long
        hr = fn(ctypes.byref(state))
        if hr == 0:
            return int(state.value)
    except Exception:
        log.debug("SHQueryUserNotificationState failed", exc_info=True)
    return QUNS_ACCEPTS_NOTIFICATIONS


def get_foreground_process_name() -> str:
    """Return lowercase executable name (e.g. 'chrome.exe') of foreground window."""
    try:
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ""
        import psutil

        return psutil.Process(pid.value).name().lower()
    except Exception:
        return ""


_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_VALUE = "EdgeIsland"


def get_auto_start() -> bool:
    """Return True if EdgeIsland is registered in HKCU Run."""
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_READ) as key:
            winreg.QueryValueEx(key, _RUN_VALUE)
            return True
    except FileNotFoundError:
        return False
    except Exception:
        return False


def set_auto_start(enabled: bool, command: str) -> bool:
    """Enable or disable EdgeIsland startup via HKCU Run registry key."""
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE
        ) as key:
            if enabled:
                winreg.SetValueEx(key, _RUN_VALUE, 0, winreg.REG_SZ, command)
            else:
                try:
                    winreg.DeleteValue(key, _RUN_VALUE)
                except FileNotFoundError:
                    pass
        return True
    except Exception:
        log.exception("Failed to update HKCU Run auto-start")
        return False

