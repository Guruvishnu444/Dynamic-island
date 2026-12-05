"""Native Windows API helpers via ctypes (single-instance, window styles, DPI, paths)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from functools import lru_cache
import os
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


@lru_cache(maxsize=1)
def system_reduced_motion() -> bool:
    """Return whether Windows has client-area animation turned off."""
    if sys.platform != "win32":
        return False
    try:
        fn = user32.SystemParametersInfoW
        fn.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
        fn.restype = wintypes.BOOL
        enabled = ctypes.c_int()
        ok = fn(0x1042, 0, ctypes.byref(enabled), 0)
        return bool(ok and not enabled.value)
    except Exception:
        return False


def get_app_dir() -> Path:
    """Return the root directory of Edge Island (source dir or frozen exe dir)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_data_dir() -> Path:
    """Return the runtime data directory (%LOCALAPPDATA%\\EdgeIsland) and ensure it exists."""
    local_app_data = os.environ.get("LOCALAPPDATA")
    base = Path(local_app_data) if local_app_data else (Path.home() / "AppData" / "Local")
    data_dir = base / "EdgeIsland"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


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


class _PROCESS_POWER_THROTTLING_STATE(ctypes.Structure):
    _fields_ = [
        ("Version", wintypes.ULONG),
        ("ControlMask", wintypes.ULONG),
        ("StateMask", wintypes.ULONG),
    ]


_PROCESS_POWER_THROTTLING = 4
_PROCESS_POWER_THROTTLING_EXECUTION_SPEED = 0x1


def set_efficiency_throttling_disabled(disabled: bool) -> bool:
    """Disable Windows 11 EcoQoS efficiency throttling during animations, or restore OS default."""
    try:
        fn = getattr(kernel32, "SetProcessInformation", None)
        if fn is None:
            return False
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        fn.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        fn.restype = wintypes.BOOL
        state = _PROCESS_POWER_THROTTLING_STATE(
            1,
            _PROCESS_POWER_THROTTLING_EXECUTION_SPEED if disabled else 0,
            0,
        )
        return bool(
            fn(
                kernel32.GetCurrentProcess(),
                _PROCESS_POWER_THROTTLING,
                ctypes.byref(state),
                ctypes.sizeof(state),
            )
        )
    except Exception:
        return False


VK_CAPITAL = 0x14
VK_NUMLOCK = 0x90


def is_toggle_key_on(vk_code: int) -> bool:
    """Return True if a toggle key (VK_CAPITAL / VK_NUMLOCK) is currently toggled ON."""
    try:
        return bool(user32.GetKeyState(vk_code) & 0x0001)
    except Exception:
        return False


def _capability_in_use(cap_name: str) -> bool:
    """Check CapabilityAccessManager\\ConsentStore\\<cap> for active camera/mic session."""
    import winreg

    base = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\{cap_name}"

    def _scan_key(root_key) -> bool:
        try:
            sub_count = winreg.QueryInfoKey(root_key)[0]
        except OSError:
            return False
        for i in range(sub_count):
            try:
                sub_name = winreg.EnumKey(root_key, i)
                with winreg.OpenKey(root_key, sub_name, 0, winreg.KEY_READ) as sk:
                    if sub_name == "NonPackaged":
                        if _scan_key(sk):
                            return True
                        continue
                    try:
                        start_ts, _ = winreg.QueryValueEx(sk, "LastUsedTimeStart")
                        try:
                            stop_ts, _ = winreg.QueryValueEx(sk, "LastUsedTimeStop")
                        except FileNotFoundError:
                            stop_ts = 0
                        if isinstance(start_ts, int) and start_ts > 0 and (
                            not isinstance(stop_ts, int) or stop_ts == 0 or stop_ts < start_ts
                        ):
                            return True
                    except FileNotFoundError:
                        pass
            except OSError:
                continue
        return False

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base, 0, winreg.KEY_READ) as root:
            return _scan_key(root)
    except OSError:
        return False


def check_privacy_sensors() -> tuple[bool, bool]:
    """Return (webcam_active, microphone_active) via Windows ConsentStore registry."""
    return _capability_in_use("webcam"), _capability_in_use("microphone")


def send_ipc_pop_out(server_name: str = "EdgeIsland_IPC_v1", timeout_ms: int = 400) -> bool:
    """Signal a running Edge Island instance via QLocalSocket to pop open."""
    try:
        from PySide6.QtNetwork import QLocalSocket

        sock = QLocalSocket()
        sock.connectToServer(server_name)
        if not sock.waitForConnected(timeout_ms):
            return False
        sock.write(b"POP_OUT\n")
        sock.flush()
        sock.waitForBytesWritten(timeout_ms)
        sock.disconnectFromServer()
        return True
    except Exception:
        return False




