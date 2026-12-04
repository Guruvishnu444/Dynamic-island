"""Global Win32 RegisterHotKey manager using QAbstractNativeEventFilter (event-driven)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import Any, Callable, Optional

from PySide6.QtCore import QAbstractNativeEventFilter, QObject
from PySide6.QtWidgets import QApplication

from edge_island.core.config import ConfigManager
from edge_island.core.event_bus import EventBus
from edge_island.core.logger import get_logger

log = get_logger("hotkeys")

user32 = ctypes.WinDLL("user32", use_last_error=True)

WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

_SPECIAL_VK: dict[str, int] = {
    "space": 0x20,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "insert": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "plus": 0xBB,
    "minus": 0xBD,
    "mediaplaypause": 0xB3,
    "medianext": 0xB0,
    "mediaprev": 0xB1,
    "volumemute": 0xAD,
    "volumedown": 0xAE,
    "volumeup": 0xAF,
}
for _i in range(1, 25):
    _SPECIAL_VK[f"f{_i}"] = 0x6F + _i


def parse_hotkey(spec: str) -> Optional[tuple[int, int]]:
    """Parse 'Ctrl+Alt+Space' into (modifiers, virtual_key)."""
    if not spec or not isinstance(spec, str):
        return None
    parts = [p.strip() for p in spec.split("+") if p.strip()]
    if not parts:
        return None

    mods = MOD_NOREPEAT
    key_token = parts[-1].lower()
    for mod in parts[:-1]:
        m = mod.lower()
        if m in ("ctrl", "control"):
            mods |= MOD_CONTROL
        elif m == "alt":
            mods |= MOD_ALT
        elif m == "shift":
            mods |= MOD_SHIFT
        elif m in ("win", "super", "meta"):
            mods |= MOD_WIN
        else:
            log.warning("Unknown hotkey modifier '%s' in '%s'", mod, spec)
            return None

    vk: Optional[int] = _SPECIAL_VK.get(key_token)
    if vk is None and len(key_token) == 1:
        ch = key_token.upper()
        if ("A" <= ch <= "Z") or ("0" <= ch <= "9"):
            vk = ord(ch)
    if vk is None:
        log.warning("Unknown hotkey key '%s' in '%s'", key_token, spec)
        return None
    return mods, vk


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", wintypes.POINT),
    ]


class _WinHotkeyFilter(QAbstractNativeEventFilter):
    def __init__(self, on_hotkey_id: Callable[[int], None]) -> None:
        super().__init__()
        self._on_hotkey_id = on_hotkey_id

    def nativeEventFilter(self, eventType, message):
        if eventType == b"windows_generic_MSG":
            msg = _MSG.from_address(int(message))
            if msg.message == WM_HOTKEY:
                self._on_hotkey_id(int(msg.wParam))
                return True, 0
        return False, 0


class HotkeyManager(QObject):
    """Registers configurable global Win32 hotkeys and dispatches actions."""

    def __init__(
        self,
        config: ConfigManager,
        event_bus: EventBus,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._bus = event_bus
        self._registered: dict[int, str] = {}
        self._next_id = 100
        self._filter = _WinHotkeyFilter(self._handle_hotkey)

        qt_app = QApplication.instance()
        if qt_app is not None:
            qt_app.installNativeEventFilter(self._filter)

        self._bus.subscribe("config_reloaded", self._on_config_reloaded)
        self.register_from_config()

    def register_from_config(self) -> None:
        """Unregister previous hotkeys and register all entries in config.hotkeys."""
        self.unregister_all()
        hotkeys = self._config.get("hotkeys", default={})
        if not isinstance(hotkeys, dict):
            return

        for action, combo in hotkeys.items():
            if not combo:
                continue
            parsed = parse_hotkey(str(combo))
            if parsed is None:
                continue
            mods, vk = parsed
            hk_id = self._next_id
            self._next_id += 1
            if user32.RegisterHotKey(None, hk_id, mods, vk):
                self._registered[hk_id] = action
                log.debug("Registered hotkey %s -> %s (id=%d)", combo, action, hk_id)
            else:
                err = ctypes.get_last_error()
                log.warning("Failed to register hotkey '%s' for %s (err=%d)", combo, action, err)

    def unregister_all(self) -> None:
        for hk_id in list(self._registered.keys()):
            user32.UnregisterHotKey(None, hk_id)
        self._registered.clear()

    def stop(self) -> None:
        self.unregister_all()
        qt_app = QApplication.instance()
        if qt_app is not None:
            qt_app.removeNativeEventFilter(self._filter)

    def _handle_hotkey(self, hk_id: int) -> None:
        action = self._registered.get(hk_id)
        if not action:
            return
        log.debug("Hotkey triggered: %s", action)
        self._bus.emit("hotkey_triggered", action)

        if action == "toggle_island":
            self._bus.emit("island_toggle_visible", None)
        elif action == "play_pause":
            self._bus.emit("media_action", "play_pause")
        elif action == "next_track":
            self._bus.emit("media_action", "next")
        elif action == "prev_track":
            self._bus.emit("media_action", "prev")
        elif action == "volume_up":
            step = int(self._config.get("behavior", "scroll_step", default=4))
            self._bus.emit("volume_delta", step)
        elif action == "volume_down":
            step = int(self._config.get("behavior", "scroll_step", default=4))
            self._bus.emit("volume_delta", -step)

    def _on_config_reloaded(self, _event: str, _data: Any) -> None:
        self.register_from_config()
