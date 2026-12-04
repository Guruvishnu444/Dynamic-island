"""Configuration manager with defaults, validation, safe mode, and live hot-reload."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any

from PySide6.QtCore import QFileSystemWatcher, QObject, QTimer

from edge_island.core.event_bus import EventBus
from edge_island.core.logger import get_logger

log = get_logger("config")

VALID_DOCK_SIDES = ("top", "bottom", "left", "right")
VALID_EASINGS = ("OutBack", "OutCubic", "OutQuint", "InOutCubic")

DEFAULT_CONFIG: dict[str, Any] = {
    "general": {
        "monitor": 0,
        "dock_side": "top",
        "notch_style": False,
        "edge_offset": 8,
        "theme": "default",
        "auto_start": False,
        "safe_mode_notify": True,
    },
    "sizes": {
        "idle_width": 164,
        "idle_height": 32,
        "compact_width": 290,
        "compact_height": 42,
        "expanded_width": 440,
        "expanded_height": 230,
        "edge_line_length": 116,
        "edge_line_thickness": 5,
        "corner_radius": 18,
        "notch_radius": 16,
    },
    "behavior": {
        "hover_expand": True,
        "hover_delay_ms": 200,
        "collapse_delay_ms": 380,
        "edge_hide_when_idle": True,
        "edge_hide_delay_ms": 900,
        "edge_reveal_delay_ms": 40,
        "edge_trigger_zone_px": 8,
        "click_to_pin": True,
        "scroll_volume": True,
        "scroll_step": 4,
        "middle_click_play_pause": True,
        "auto_hide_fullscreen": True,
        "auto_hide_mode": "hide",
        "auto_hide_rules": {},
    },
    "animation": {
        "duration_ms": 260,
        "easing": "OutBack",
        "spring_overshoot": 1.15,
        "glow_enabled": True,
        "glow_blur": 24,
    },
    "hotkeys": {
        "toggle_island": "Ctrl+Alt+I",
        "play_pause": "Ctrl+Alt+P",
        "next_track": "Ctrl+Alt+Right",
        "prev_track": "Ctrl+Alt+Left",
        "volume_up": "Ctrl+Alt+Up",
        "volume_down": "Ctrl+Alt+Down",
    },
    "activities": {
        "volume_duration_ms": 1800,
        "clipboard_duration_ms": 2200,
        "charging_duration_ms": 2500,
        "notification_duration_ms": 4000,
    },
    "modules": {
        "enabled": [
            "media",
            "volume",
            "quick_apps",
            "system_stats",
            "clock",
            "timer",
            "clipboard",
            "mascot",
        ],
        "order": [
            "media",
            "volume",
            "quick_apps",
            "system_stats",
            "clock",
            "timer",
            "lyrics",
            "visualizer",
            "clipboard",
            "weather",
            "notifications",
            "mascot",
        ],
    },
    "module_settings": {
        "quick_apps": {
            "items": [],
        },
        "system_stats": {
            "poll_interval_ms": 2000,
            "show_temperature": True,
        },
        "clock": {
            "use_24h": False,
            "show_seconds": False,
        },
        "timer": {
            "presets_minutes": [1, 5, 15, 25],
            "pomodoro_work_min": 25,
            "pomodoro_break_min": 5,
        },
        "lyrics": {
            "enabled": False,
            "network_enabled": False,
        },
        "visualizer": {
            "enabled": False,
            "fps": 24,
            "bar_count": 16,
        },
        "clipboard": {
            "max_items": 40,
            "max_image_kb": 1024,
            "show_toast": True,
        },
        "weather": {
            "enabled": False,
            "network_enabled": False,
            "city": "Bengaluru",
            "latitude": 12.9716,
            "longitude": 77.5946,
            "unit": "celsius",
            "refresh_minutes": 30,
        },
        "notifications": {
            "enabled": False,
        },
        "mascot": {
            "enabled": True,
            "eye_color": "",
        },
    },
}


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge override onto a deep copy of base."""
    result = copy.deepcopy(base)
    for key, val in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(val, dict):
            result[key] = deep_merge(result[key], val)
        else:
            result[key] = copy.deepcopy(val)
    return result


def _clamp_int(val: Any, minimum: int, maximum: int, default: int) -> int:
    try:
        num = int(val)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, num))


class ConfigManager(QObject):
    """Loads, validates, saves, and hot-reloads config.json."""

    def __init__(
        self,
        config_path: Path,
        event_bus: EventBus,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.path = config_path
        self._bus = event_bus
        self.data: dict[str, Any] = copy.deepcopy(DEFAULT_CONFIG)
        self.safe_mode: bool = False
        self.safe_mode_reason: str = ""
        self._last_hash: str = ""
        self._suppress_reload: bool = False

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(150)
        self._debounce.timeout.connect(self._reload_from_disk)

        self._watcher = QFileSystemWatcher(self)
        self._watcher.fileChanged.connect(self._on_fs_event)
        self._watcher.directoryChanged.connect(self._on_fs_event)

        self.load(initial=True)
        self._ensure_watched()

    def load(self, initial: bool = False) -> bool:
        """Load config.json, falling back to safe mode defaults on error."""
        if not self.path.exists():
            log.info("config.json missing; creating default at %s", self.path)
            self.data = copy.deepcopy(DEFAULT_CONFIG)
            self.safe_mode = False
            self.safe_mode_reason = ""
            self.save(self.data)
            return True

        try:
            raw_text = self.path.read_text(encoding="utf-8")
            content_hash = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
            if not initial and content_hash == self._last_hash:
                return False

            parsed = json.loads(raw_text)
            if not isinstance(parsed, dict):
                raise ValueError("Top-level config.json value must be a JSON object.")

            merged = deep_merge(DEFAULT_CONFIG, parsed)
            self._validate(merged)
            self.data = merged
            self._last_hash = content_hash
            self.safe_mode = False
            self.safe_mode_reason = ""
            log.info("Configuration loaded cleanly from %s", self.path)
            if not initial:
                self._bus.emit("config_reloaded", self.data)
            return True
        except Exception as exc:
            log.warning("Invalid config.json (%s); activating safe mode defaults", exc)
            self.data = copy.deepcopy(DEFAULT_CONFIG)
            self.safe_mode = True
            self.safe_mode_reason = str(exc)
            if not initial:
                self._bus.emit("config_safe_mode", self.safe_mode_reason)
                self._bus.emit("config_reloaded", self.data)
            return False

    def save(self, data: dict[str, Any] | None = None) -> None:
        """Persist configuration to disk without triggering a self-reload."""
        if data is not None:
            merged = deep_merge(DEFAULT_CONFIG, data)
            self._validate(merged)
            self.data = merged

        serialized = json.dumps(self.data, indent=2, ensure_ascii=False) + "\n"
        self._last_hash = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
        self._suppress_reload = True
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(serialized, encoding="utf-8")
        finally:
            QTimer.singleShot(250, self._clear_suppress)

    def get(self, *keys: str, default: Any = None) -> Any:
        """Safely retrieve a nested config value."""
        cur: Any = self.data
        for key in keys:
            if not isinstance(cur, dict) or key not in cur:
                return default
            cur = cur[key]
        return cur

    def set_value(self, value: Any, *keys: str, save: bool = True, emit: bool = True) -> None:
        """Set a nested config value and optionally persist & notify."""
        if not keys:
            return
        cur = self.data
        for key in keys[:-1]:
            if key not in cur or not isinstance(cur[key], dict):
                cur[key] = {}
            cur = cur[key]
        cur[keys[-1]] = value
        self._validate(self.data)
        if save:
            self.save()
        if emit:
            self._bus.emit("config_reloaded", self.data)

    def _validate(self, cfg: dict[str, Any]) -> None:
        gen = cfg["general"]
        if gen.get("dock_side") not in VALID_DOCK_SIDES:
            gen["dock_side"] = "top"
        gen["edge_offset"] = _clamp_int(gen.get("edge_offset"), 0, 120, 8)
        gen["monitor"] = _clamp_int(gen.get("monitor"), 0, 16, 0)

        sizes = cfg["sizes"]
        sizes["idle_width"] = _clamp_int(sizes.get("idle_width"), 60, 600, 164)
        sizes["idle_height"] = _clamp_int(sizes.get("idle_height"), 20, 120, 32)
        sizes["compact_width"] = _clamp_int(sizes.get("compact_width"), 140, 800, 290)
        sizes["compact_height"] = _clamp_int(sizes.get("compact_height"), 28, 160, 42)
        sizes["expanded_width"] = _clamp_int(sizes.get("expanded_width"), 240, 1000, 440)
        sizes["expanded_height"] = _clamp_int(sizes.get("expanded_height"), 120, 700, 230)
        sizes["edge_line_length"] = _clamp_int(sizes.get("edge_line_length"), 40, 360, 116)
        sizes["edge_line_thickness"] = _clamp_int(sizes.get("edge_line_thickness"), 3, 12, 5)
        sizes["corner_radius"] = _clamp_int(sizes.get("corner_radius"), 4, 48, 18)
        sizes["notch_radius"] = _clamp_int(sizes.get("notch_radius"), 4, 40, 16)

        beh = cfg["behavior"]
        beh["hover_delay_ms"] = _clamp_int(beh.get("hover_delay_ms"), 0, 2000, 200)
        beh["collapse_delay_ms"] = _clamp_int(beh.get("collapse_delay_ms"), 50, 3000, 380)
        beh["edge_hide_delay_ms"] = _clamp_int(beh.get("edge_hide_delay_ms"), 150, 5000, 900)
        beh["edge_reveal_delay_ms"] = _clamp_int(beh.get("edge_reveal_delay_ms"), 0, 500, 50)
        beh["edge_trigger_zone_px"] = _clamp_int(beh.get("edge_trigger_zone_px"), 2, 24, 6)
        beh["scroll_step"] = _clamp_int(beh.get("scroll_step"), 1, 20, 4)

        anim = cfg["animation"]
        anim["duration_ms"] = _clamp_int(anim.get("duration_ms"), 50, 1500, 260)
        if anim.get("easing") not in VALID_EASINGS:
            anim["easing"] = "OutBack"
        anim["glow_blur"] = _clamp_int(anim.get("glow_blur"), 0, 64, 24)

    def _ensure_watched(self) -> None:
        watched_dirs = set(self._watcher.directories())
        watched_files = set(self._watcher.files())
        parent_str = str(self.path.parent)
        file_str = str(self.path)
        if parent_str not in watched_dirs and self.path.parent.exists():
            self._watcher.addPath(parent_str)
        if file_str not in watched_files and self.path.exists():
            self._watcher.addPath(file_str)

    def _on_fs_event(self, _path: str) -> None:
        if self._suppress_reload:
            return
        self._ensure_watched()
        self._debounce.start()

    def _reload_from_disk(self) -> None:
        if self._suppress_reload:
            return
        self.load(initial=False)
        self._ensure_watched()

    def _clear_suppress(self) -> None:
        self._suppress_reload = False
