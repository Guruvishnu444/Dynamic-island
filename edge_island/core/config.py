"""Configuration manager with defaults, validation, safe mode, and live hot-reload."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import shutil
import time
from typing import Any

from PySide6.QtCore import QFileSystemWatcher, QObject, QTimer
from PySide6.QtGui import QColor

from edge_island.core.event_bus import EventBus
from edge_island.core.logger import get_logger
from edge_island.core.persistence import atomic_write_text

log = get_logger("config")

CONFIG_VERSION = 7
VALID_DOCK_SIDES = ("top", "bottom", "left", "right")
VALID_SHAPES = ("pill", "notch", "rounded-rect")
VALID_EASINGS = ("Smooth", "Snappy", "Bouncy")

DEFAULT_CONFIG: dict[str, Any] = {
    "config_version": CONFIG_VERSION,
    "general": {
        "monitor": "primary",
        "dock_side": "top",
        "theme": "prism",
        "auto_start": False,
        "automatic_updates": True,
        "safe_mode_notify": True,
    },
    "appearance": {
        "scale": 1.0,
        "offset_x": 0,
        "offset_y": 0,
        "shape": "pill",
    },
    "edge_line": {
        "length": 120,
        "thickness": 4,
        "offset": 0,
        "color": "#000000",
        "hide_when_idle": False,
        "reveal_delay_ms": 60,
        "collapse_delay_ms": 45,
    },
    "sizes": {
        "idle_width": 164,
        "idle_height": 32,
        "compact_width": 290,
        "compact_height": 42,
        "expanded_width": 464,
        "expanded_height": 220,
        "corner_radius": 24,
        "notch_radius": 16,
    },
    "behavior": {
        "hover_expand": True,
        "hover_delay_ms": 160,
        "click_to_pin": True,
        "middle_click_play_pause": True,
        "scroll_invert": False,
        "scroll_wrap": True,
        "remember_last_page": True,
        "last_page_id": "",
        "scroll_smoothing": 0.35,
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
        "page_transition": "shared_axis_y",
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
            "calendar",
            "system_stats",
            "clipboard",
            "file_tray",
        ],
        "order": [
            "media",
            "sticky_notes",
            "timer",
            "calendar",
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
        if key in result and isinstance(result[key], dict):
            if isinstance(val, dict):
                result[key] = deep_merge(result[key], val)
            # A malformed section must not replace its validated defaults.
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

        edge_cfg = work.setdefault("edge_line", {})
        if isinstance(edge_cfg, dict):
            # Preserve custom delays, including older configs with only a behavior entry.
            behavior = work.get("behavior", {})
            if isinstance(behavior, dict) and "collapse_delay_ms" in behavior:
                edge_cfg.setdefault("collapse_delay_ms", behavior["collapse_delay_ms"])
            old_delay = 90 if old_ver == 6 else 450
            if edge_cfg.get("collapse_delay_ms") in (old_delay, str(old_delay)):
                edge_cfg["collapse_delay_ms"] = DEFAULT_CONFIG["edge_line"]["collapse_delay_ms"]

            sizes = work.get("sizes", {})
            if isinstance(sizes, dict):
                if "edge_line_length" in sizes and "length" not in edge_cfg:
                    edge_cfg["length"] = sizes["edge_line_length"]
                if "edge_line_thickness" in sizes and "thickness" not in edge_cfg:
                    edge_cfg["thickness"] = sizes["edge_line_thickness"]

        if not isinstance(old_ver, int) or old_ver < 4:
            modules = work.setdefault("modules", {})
            if isinstance(modules, dict):
                enabled = modules.get("enabled")
                if isinstance(enabled, list) and "calendar" not in enabled:
                    enabled.append("calendar")
                    migrated = True
                order = modules.get("order")
                if isinstance(order, list) and "calendar" not in order:
                    timer_index = order.index("timer") + 1 if "timer" in order else len(order)
                    order.insert(timer_index, "calendar")
                    migrated = True

        if not isinstance(old_ver, int) or old_ver < 5:
            if isinstance(gen, dict) and gen.get("theme") in ("default", "mono_black", "mono_white"):
                gen["theme"] = "default"
                migrated = True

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


def _strict_bool(value: Any, default: bool) -> bool:
    """Parse security-sensitive switches without treating nonempty text as true."""
    return value if isinstance(value, bool) else default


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
            log.info("config.json missing; creating defaults")
            self.data = copy.deepcopy(DEFAULT_CONFIG)
            self.safe_mode = False
            self.safe_mode_reason = ""
            self.save(self.data)
            return True

        try:
            if self.path.stat().st_size > 1_000_000:
                raise ValueError("config.json exceeds the 1 MB limit")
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
                log.info("Configuration loaded cleanly")
            if not initial:
                self._bus.emit("config_reloaded", self.data)
            return True
        except Exception as exc:
            log.warning("Invalid config.json (%s); checking backup", type(exc).__name__)
            if self._recover_backup(initial):
                return True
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
        atomic_write_text(self.path, serialized, keep_backup=True)
        self._last_hash = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
        self._ensure_watched()

    def _recover_backup(self, initial: bool) -> bool:
        backup = self.path.with_suffix(self.path.suffix + ".bak")
        if not backup.exists():
            return False
        try:
            parsed = json.loads(backup.read_text(encoding="utf-8"))
            if not isinstance(parsed, dict):
                return False
            recovered, _migrated, _dropped = migrate_config(parsed)
            self._validate(recovered)
            corrupt_copy = self.path.with_name(
                f"{self.path.stem}.corrupt.{int(time.time())}{self.path.suffix}"
            )
            if self.path.exists():
                shutil.copy2(self.path, corrupt_copy)
            serialized = json.dumps(recovered, indent=2, ensure_ascii=False) + "\n"
            atomic_write_text(self.path, serialized)
            self._last_hash = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
            self.data = recovered
            self.safe_mode = False
            self.safe_mode_reason = ""
            log.warning("Recovered config.json from its valid backup")
            if not initial:
                self._bus.emit("config_reloaded", self.data)
            self._ensure_watched()
            return True
        except Exception as exc:
            log.warning("Config backup recovery failed (%s)", type(exc).__name__)
            return False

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
        gen["auto_start"] = _strict_bool(gen.get("auto_start"), False)
        gen["automatic_updates"] = _strict_bool(gen.get("automatic_updates"), True)
        gen["safe_mode_notify"] = _strict_bool(gen.get("safe_mode_notify"), True)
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
        col = str(el.get("color", DEFAULT_CONFIG["edge_line"]["color"])).strip()
        if col.lower() in ("auto", "white", "black"):
            el["color"] = col.lower()
        elif not QColor(col).isValid():
            el["color"] = DEFAULT_CONFIG["edge_line"]["color"]
        el["hide_when_idle"] = _strict_bool(el.get("hide_when_idle"), False)
        el["reveal_delay_ms"] = _clamp_int(el.get("reveal_delay_ms"), 0, 500, 60)
        el["collapse_delay_ms"] = _clamp_int(
            el.get("collapse_delay_ms"), 0, 3000, DEFAULT_CONFIG["edge_line"]["collapse_delay_ms"]
        )

        sizes = cfg["sizes"]
        sizes["idle_width"] = _clamp_int(sizes.get("idle_width"), 60, 600, 164)
        sizes["idle_height"] = _clamp_int(sizes.get("idle_height"), 20, 120, 32)
        sizes["compact_width"] = _clamp_int(sizes.get("compact_width"), 140, 800, 290)
        sizes["compact_height"] = _clamp_int(sizes.get("compact_height"), 28, 160, 42)
        sizes["expanded_width"] = _clamp_int(sizes.get("expanded_width"), 240, 1000, 464)
        sizes["expanded_height"] = _clamp_int(
            sizes.get("expanded_height"), 120, 700, DEFAULT_CONFIG["sizes"]["expanded_height"]
        )
        sizes["corner_radius"] = _clamp_int(sizes.get("corner_radius"), 4, 48, 24)
        sizes["notch_radius"] = _clamp_int(sizes.get("notch_radius"), 4, 40, 16)

        beh = cfg["behavior"]
        for key, default in (
            ("hover_expand", True),
            ("middle_click_play_pause", True),
            ("scroll_invert", False),
            ("scroll_wrap", True),
            ("remember_last_page", True),
            ("auto_hide_fullscreen", True),
        ):
            beh[key] = _strict_bool(beh.get(key), default)
        beh["hover_delay_ms"] = _clamp_int(beh.get("hover_delay_ms"), 0, 2000, 160)
        auto_hide_mode = str(beh.get("auto_hide_mode", "hide")).lower()
        beh["auto_hide_mode"] = auto_hide_mode if auto_hide_mode in ("hide", "minimal") else "hide"
        beh["last_page_id"] = (
            beh.get("last_page_id", "")[:64]
            if isinstance(beh.get("last_page_id", ""), str)
            else ""
        )
        beh["scroll_smoothing"] = round(_clamp_float(beh.get("scroll_smoothing"), 0.0, 1.0, 0.35), 2)
        beh["snap_strength"] = round(_clamp_float(beh.get("snap_strength"), 0.0, 1.0, 0.5), 2)

        anim = cfg["animation"]
        if anim.get("preset") not in VALID_EASINGS:
            anim["preset"] = "Snappy"
        anim["speed"] = round(_clamp_float(anim.get("speed"), 0.5, 2.0, 1.0), 2)
        anim["stiffness"] = _clamp_float(anim.get("stiffness"), 60.0, 900.0, 340.0)
        anim["damping"] = _clamp_float(anim.get("damping"), 6.0, 80.0, 28.0)
        if anim.get("page_transition") not in ("shared_axis_y", "slide_fade", "slide", "fade", "none"):
            anim["page_transition"] = "shared_axis_y"
        if anim.get("reduce_motion") not in ("auto", "on", "off"):
            anim["reduce_motion"] = "auto"
        debug = cfg.setdefault("debug", {})
        debug["frame_stats"] = _strict_bool(debug.get("frame_stats"), False)
        debug["page_input"] = _strict_bool(debug.get("page_input"), False)

        ind = cfg["indicators"]
        ind["privacy_dots"] = _strict_bool(ind.get("privacy_dots"), True)
        ind["dnd_pill"] = _strict_bool(ind.get("dnd_pill"), True)
        ind["lock_keys_pill"] = _strict_bool(ind.get("lock_keys_pill"), False)

        modules = cfg.get("modules")
        if not isinstance(modules, dict):
            modules = cfg["modules"] = copy.deepcopy(DEFAULT_CONFIG["modules"])
        for list_key in ("enabled", "order"):
            values = modules.get(list_key)
            if not isinstance(values, list):
                values = DEFAULT_CONFIG["modules"][list_key]
            modules[list_key] = list(dict.fromkeys(
                item for item in values if isinstance(item, str) and len(item) <= 64
            ))

        module_settings = cfg.get("module_settings")
        if not isinstance(module_settings, dict):
            module_settings = cfg["module_settings"] = copy.deepcopy(DEFAULT_CONFIG["module_settings"])
        for module_id, settings in module_settings.items():
            if isinstance(settings, dict) and "enabled" in settings:
                default_enabled = bool(
                    DEFAULT_CONFIG["module_settings"].get(module_id, {}).get("enabled", False)
                )
                settings["enabled"] = _strict_bool(settings["enabled"], default_enabled)

        for module_id in ("lyrics", "weather"):
            settings = module_settings.get(module_id)
            if isinstance(settings, dict):
                settings["network_enabled"] = _strict_bool(settings.get("network_enabled"), False)

        clipboard = module_settings.get("clipboard")
        if isinstance(clipboard, dict):
            clipboard["persist_history"] = _strict_bool(clipboard.get("persist_history"), False)
            clipboard["show_toast"] = _strict_bool(clipboard.get("show_toast"), True)
            clipboard["max_items"] = _clamp_int(clipboard.get("max_items"), 5, 500, 40)
            clipboard["max_image_kb"] = _clamp_int(clipboard.get("max_image_kb"), 64, 8192, 1024)

        weather = module_settings.get("weather")
        if isinstance(weather, dict):
            city = weather.get("city", "Bengaluru")
            if not isinstance(city, str):
                city = "Bengaluru"
            weather["city"] = " ".join(city.split())[:80] or "Local"
            weather["latitude"] = _clamp_float(weather.get("latitude"), -90.0, 90.0, 12.9716)
            weather["longitude"] = _clamp_float(weather.get("longitude"), -180.0, 180.0, 77.5946)
            weather["refresh_minutes"] = _clamp_int(weather.get("refresh_minutes"), 5, 240, 30)
            if weather.get("unit") not in ("celsius", "fahrenheit"):
                weather["unit"] = "celsius"

        timer_settings = module_settings.get("timer")
        if isinstance(timer_settings, dict):
            presets = timer_settings.get("presets_minutes", [1, 5, 15, 25])
            if not isinstance(presets, list):
                presets = [1, 5, 15, 25]
            timer_settings["presets_minutes"] = [
                _clamp_int(value, 1, 240, 5) for value in presets[:12]
            ] or [1, 5, 15, 25]
            timer_settings["pomodoro_work_min"] = _clamp_int(
                timer_settings.get("pomodoro_work_min"), 1, 240, 25
            )
            timer_settings["pomodoro_break_min"] = _clamp_int(
                timer_settings.get("pomodoro_break_min"), 1, 120, 5
            )

        lyr = module_settings.get("lyrics")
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
        self._ensure_watched()
        self._debounce.start()

    def _reload_from_disk(self) -> None:
        self.load(initial=False)
        self._ensure_watched()
