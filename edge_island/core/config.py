"""Configuration manager with defaults, validation, safe mode, and live hot-reload."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any

from PySide6.QtCore import QFileSystemWatcher, QObject, QTimer
from PySide6.QtGui import QColor

from edge_island.core.event_bus import EventBus
from edge_island.core.logger import get_logger

log = get_logger("config")

CONFIG_VERSION = 3
VALID_DOCK_SIDES = ("top", "bottom", "left", "right")
VALID_SHAPES = ("pill", "notch", "rounded-rect")
VALID_EASINGS = ("Smooth", "Snappy", "Bouncy")

DEFAULT_CONFIG: dict[str, Any] = {
    "config_version": CONFIG_VERSION,
    "general": {
        "monitor": "primary",
        "dock_side": "top",
        "theme": "default",
        "auto_start": False,
        "safe_mode_notify": True,
    },
    "appearance": {
        "scale": 1.0,
        "offset_x": 0,
        "offset_y": 0,
        "shape": "pill",
        "border": True,
    },
    "edge_line": {
        "length": 120,
        "thickness": 4,
        "offset": 0,
        "color": "auto",
        "hide_when_idle": False,
        "reveal_delay_ms": 60,
        "collapse_delay_ms": 450,
    },
    "sizes": {
        "idle_width": 164,
        "idle_height": 32,
        "compact_width": 290,
        "compact_height": 42,
        "expanded_width": 440,
        "expanded_height": 230,
        "corner_radius": 18,
        "notch_radius": 16,
    },
    "behavior": {
        "hover_expand": True,
        "hover_delay_ms": 160,
        "collapse_delay_ms": 450,
        "click_to_pin": True,
        "middle_click_play_pause": True,
        "scroll_invert": False,
        "scroll_wrap": True,
        "remember_last_page": True,
        "last_page_id": "",
        "scroll_smoothing": 0.55,
        "snap_strength": 0.5,
        "auto_hide_fullscreen": True,
        "auto_hide_mode": "hide",
        "auto_hide_rules": {},
    },
    "animation": {
        "preset": "Snappy",
        "speed": 1.0,
        "stiffness": 340,
        "damping": 28,
        "page_transition": "slide_fade",
        "active_glow": True,
        "reduce_motion": "auto",
    },
    "indicators": {
        "privacy_dots": True,
        "dnd_pill": True,
        "lock_keys_pill": False,
    },
    "hotkeys": {
        "toggle_island": "Ctrl+Alt+I",
        "hide_show": "Ctrl+Alt+D",
        "play_pause": "Ctrl+Alt+P",
        "next_track": "Ctrl+Alt+Right",
        "prev_track": "Ctrl+Alt+Left",
        "quick_note": "Ctrl+Alt+N",
    },
    "activities": {
        "clipboard_duration_ms": 2200,
        "charging_duration_ms": 2500,
        "notification_duration_ms": 4000,
    },
    "modules": {
        "enabled": [
            "media",
            "sticky_notes",
            "timer",
            "system_stats",
            "clipboard",
            "file_tray",
        ],
        "order": [
            "media",
            "sticky_notes",
            "timer",
            "system_stats",
            "clipboard",
            "file_tray",
            "lyrics",
            "weather",
            "notifications",
            "visualizer",
            "mascot",
        ],
    },
    "module_settings": {
        "sticky_notes": {
            "palette": "monochrome",
        },
        "system_stats": {
            "poll_interval_ms": 1000,
            "show_temperature": True,
            "sparklines": False,
        },
        "media": {
            "animations": True,
            "equalizer": True,
            "art_style": "square",
        },
        "timer": {
            "presets_minutes": [1, 5, 15, 25],
            "pomodoro_work_min": 25,
            "pomodoro_break_min": 5,
        },
        "lyrics": {
            "enabled": False,
            "network_enabled": False,
            "sync_offset_ms": 0,
        },
        "visualizer": {
            "enabled": False,
            "fps": 24,
            "bar_count": 16,
        },
        "clipboard": {
            "persist_history": False,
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
            "enabled": False,
            "eye_color": "",
        },
    },
    "debug": {
        "frame_stats": False,
        "page_input": False,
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


_REMOVED_MODULES = {"volume", "quick_apps", "clock"}
_OPEN_DICT_PATHS = {("behavior", "auto_hide_rules"), ("module_settings",)}


def _prune_unknown(
    schema: dict[str, Any], data: dict[str, Any], prefix: tuple[str, ...], dropped: list[str]
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in data.items():
        path = prefix + (k,)
        if k not in schema:
            dropped.append(".".join(path))
            continue
        if isinstance(v, dict) and isinstance(schema[k], dict) and path not in _OPEN_DICT_PATHS:
            out[k] = _prune_unknown(schema[k], v, path, dropped)
        else:
            out[k] = v
    return out


def migrate_config(parsed: dict[str, Any]) -> tuple[dict[str, Any], bool, list[str]]:
    """Migrate an older config dict onto DEFAULT_CONFIG, dropping obsolete keys."""
    work = copy.deepcopy(parsed)
    old_ver = work.get("config_version", 1)
    dropped: list[str] = []
    migrated = False

    if not isinstance(old_ver, int) or old_ver < CONFIG_VERSION:
        migrated = True
        gen = work.get("general", {})
        if isinstance(gen, dict):
            if gen.get("notch_style") is True:
                work.setdefault("appearance", {})["shape"] = "notch"
            if gen.get("monitor") == 0:
                gen["monitor"] = "primary"

        sizes = work.get("sizes", {})
        if isinstance(sizes, dict):
            edge_cfg = work.setdefault("edge_line", {})
            if isinstance(edge_cfg, dict):
                if "edge_line_length" in sizes and "length" not in edge_cfg:
                    edge_cfg["length"] = sizes["edge_line_length"]
                if "edge_line_thickness" in sizes and "thickness" not in edge_cfg:
                    edge_cfg["thickness"] = sizes["edge_line_thickness"]

        if not isinstance(old_ver, int) or old_ver < 3:
            if isinstance(gen, dict) and gen.get("theme", "default") == "default":
                # Keep existing v2 users on the old monochrome palette after the default changes.
                gen["theme"] = "mono_black"
            work.setdefault("appearance", {})["border"] = False
            work.setdefault("animation", {})["active_glow"] = False

    mods = work.get("modules")
    if isinstance(mods, dict):
        for list_key in ("enabled", "order"):
            if isinstance(mods.get(list_key), list):
                filtered = [m for m in mods[list_key] if m not in _REMOVED_MODULES]
                if len(filtered) != len(mods[list_key]):
                    migrated = True
                mods[list_key] = filtered

    ms = work.get("module_settings")
    if isinstance(ms, dict):
        for rm in list(_REMOVED_MODULES):
            if rm in ms:
                ms.pop(rm, None)
                dropped.append(f"module_settings.{rm}")
                migrated = True

    pruned = _prune_unknown(DEFAULT_CONFIG, work, (), dropped)
    if dropped:
        migrated = True
    pruned["config_version"] = CONFIG_VERSION
    merged = deep_merge(DEFAULT_CONFIG, pruned)
    return merged, migrated, dropped


def _clamp_int(val: Any, minimum: int, maximum: int, default: int) -> int:
    try:
        num = int(val)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, num))


def _clamp_float(val: Any, minimum: float, maximum: float, default: float) -> float:
    try:
        num = float(val)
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

            merged, migrated, dropped = migrate_config(parsed)
            self._validate(merged)
            self.data = merged
            self._last_hash = content_hash
            self.safe_mode = False
            self.safe_mode_reason = ""
            if migrated:
                log.info(
                    "Migrated config to version %d (dropped=%s)",
                    CONFIG_VERSION,
                    dropped if dropped else "none",
                )
            else:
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
        cfg["config_version"] = CONFIG_VERSION
        gen = cfg["general"]
        if gen.get("dock_side") not in VALID_DOCK_SIDES:
            gen["dock_side"] = "top"
        mon = gen.get("monitor", "primary")
        if isinstance(mon, str) and mon.lower() in ("primary", "follow_mouse"):
            gen["monitor"] = mon.lower()
        else:
            gen["monitor"] = _clamp_int(mon, 0, 16, 0) if str(mon).isdigit() or isinstance(mon, int) else "primary"

        app_cfg = cfg["appearance"]
        app_cfg["scale"] = round(_clamp_float(app_cfg.get("scale"), 0.8, 1.3, 1.0), 2)
        app_cfg["offset_x"] = _clamp_int(app_cfg.get("offset_x"), -500, 500, 0)
        app_cfg["offset_y"] = _clamp_int(app_cfg.get("offset_y"), -500, 500, 0)
        if app_cfg.get("shape") not in VALID_SHAPES:
            app_cfg["shape"] = "pill"

        el = cfg["edge_line"]
        el["length"] = _clamp_int(el.get("length"), 40, 360, 120)
        el["thickness"] = _clamp_int(el.get("thickness"), 2, 12, 4)
        el["offset"] = _clamp_int(el.get("offset"), -500, 500, 0)
        col = str(el.get("color", "auto")).strip()
        if col.lower() in ("auto", "white", "black"):
            el["color"] = col.lower()
        elif not QColor(col).isValid():
            el["color"] = "auto"
        el["hide_when_idle"] = bool(el.get("hide_when_idle", False))
        el["reveal_delay_ms"] = _clamp_int(el.get("reveal_delay_ms"), 0, 500, 60)
        el["collapse_delay_ms"] = _clamp_int(el.get("collapse_delay_ms"), 50, 3000, 450)

        sizes = cfg["sizes"]
        sizes["idle_width"] = _clamp_int(sizes.get("idle_width"), 60, 600, 164)
        sizes["idle_height"] = _clamp_int(sizes.get("idle_height"), 20, 120, 32)
        sizes["compact_width"] = _clamp_int(sizes.get("compact_width"), 140, 800, 290)
        sizes["compact_height"] = _clamp_int(sizes.get("compact_height"), 28, 160, 42)
        sizes["expanded_width"] = _clamp_int(sizes.get("expanded_width"), 240, 1000, 440)
        sizes["expanded_height"] = _clamp_int(sizes.get("expanded_height"), 120, 700, 230)
        sizes["corner_radius"] = _clamp_int(sizes.get("corner_radius"), 4, 48, 18)
        sizes["notch_radius"] = _clamp_int(sizes.get("notch_radius"), 4, 40, 16)

        beh = cfg["behavior"]
        beh["hover_delay_ms"] = _clamp_int(beh.get("hover_delay_ms"), 0, 2000, 160)
        beh["collapse_delay_ms"] = _clamp_int(beh.get("collapse_delay_ms"), 50, 3000, 450)
        auto_hide_mode = str(beh.get("auto_hide_mode", "hide")).lower()
        beh["auto_hide_mode"] = auto_hide_mode if auto_hide_mode in ("hide", "minimal") else "hide"
        beh["scroll_invert"] = bool(beh.get("scroll_invert", False))
        beh["scroll_wrap"] = bool(beh.get("scroll_wrap", True))
        beh["remember_last_page"] = bool(beh.get("remember_last_page", True))
        beh["last_page_id"] = str(beh.get("last_page_id", ""))
        beh["scroll_smoothing"] = round(_clamp_float(beh.get("scroll_smoothing"), 0.0, 1.0, 0.55), 2)
        beh["snap_strength"] = round(_clamp_float(beh.get("snap_strength"), 0.0, 1.0, 0.5), 2)

        anim = cfg["animation"]
        if anim.get("preset") not in VALID_EASINGS:
            anim["preset"] = "Snappy"
        anim["speed"] = round(_clamp_float(anim.get("speed"), 0.5, 2.0, 1.0), 2)
        anim["stiffness"] = _clamp_float(anim.get("stiffness"), 60.0, 900.0, 340.0)
        anim["damping"] = _clamp_float(anim.get("damping"), 6.0, 80.0, 28.0)
        if anim.get("page_transition") not in ("slide_fade", "slide", "fade", "none"):
            anim["page_transition"] = "slide_fade"
        if anim.get("reduce_motion") not in ("auto", "on", "off"):
            anim["reduce_motion"] = "auto"
        anim["active_glow"] = bool(anim.get("active_glow", True))

        app_cfg["border"] = bool(app_cfg.get("border", True))

        debug = cfg.setdefault("debug", {})
        debug["frame_stats"] = bool(debug.get("frame_stats", False))
        debug["page_input"] = bool(debug.get("page_input", False))

        ind = cfg["indicators"]
        ind["privacy_dots"] = bool(ind.get("privacy_dots", True))
        ind["dnd_pill"] = bool(ind.get("dnd_pill", True))
        ind["lock_keys_pill"] = bool(ind.get("lock_keys_pill", False))

        lyr = cfg.get("module_settings", {}).get("lyrics")
        if isinstance(lyr, dict):
            lyr["sync_offset_ms"] = _clamp_int(lyr.get("sync_offset_ms"), -2000, 2000, 0)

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
