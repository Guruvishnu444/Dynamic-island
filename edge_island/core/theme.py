"""Theme loader and live hot-reload manager."""

from __future__ import annotations

import copy
import json
from pathlib import Path
import re
from typing import Any

from PySide6.QtCore import QFileSystemWatcher, QObject, QTimer
from PySide6.QtGui import QColor

from edge_island.core.event_bus import EventBus
from edge_island.core.logger import get_logger
from edge_island.core.persistence import atomic_write_text

log = get_logger("theme")

THEME_COLORS: dict[str, str] = {
    "background": "#05070B",
    "background_alt": "#0E1521",
    "surface": "#192536",
    "border": "#30425A",
    "text_primary": "#FFFFFF",
    "text_secondary": "#A9B9CD",
    "accent": "#56ADFF",
    "danger": "#FF6977",
    "divider": "rgba(255, 255, 255, 0.06)",
    "transparent": "rgba(0, 0, 0, 0)",
    "mask_black": "#000000",
    "edge_line_light": "#FFFFFF",
    "edge_line_dark": "#08080A",
    "transparent_hit": "rgba(0, 0, 0, 0.004)",
}

# Each pair supplies a foreground accent and the other end of the gradient.
PAGE_ACCENTS = {
    "media": ("#BEA5FF", "#FF83C5"),
    "sticky_notes": ("#FFD477", "#FF9664"),
    "timer": ("#62E8FF", "#6398FF"),
    "calendar": ("#FF8B94", "#FFAE74"),
    "system_stats": ("#69F0BD", "#42C6D4"),
    "clipboard": ("#85BDFF", "#AD95FF"),
    "file_tray": ("#C0ED7B", "#FFCF73"),
    "lyrics": ("#FF9FD9", "#A99BFF"),
    "weather": ("#91E1FF", "#FFD379"),
    "notifications": ("#FFB18A", "#FC86B6"),
}


def blend_color(first: QColor, second: QColor, fraction: float) -> QColor:
    return QColor.fromRgbF(*(
        a + (b - a) * fraction for a, b in zip(first.getRgbF(), second.getRgbF())
    ))


NOTE_PALETTES: dict[str, list[tuple[str, str]]] = {
    "monochrome": [
        ("Paper", "#FFFFFF"),
        ("Fog", "#8E8E93"),
        ("Graphite", "#36363B"),
        ("Ink", "#141417"),
    ],
    "classic": [
        ("Cloud", "#FFFFFF"),
        ("Silver", "#B7B7BD"),
        ("Slate", "#5C5C63"),
        ("Charcoal", "#25252B"),
    ],
}

DEFAULT_THEME: dict[str, Any] = {
    "name": "Midnight Blue",
    **{key: THEME_COLORS[key] for key in (
        "background", "background_alt", "surface", "border",
        "text_primary", "text_secondary", "accent", "danger",
    )},
    "opacity": 0.97,
    "font_family": "Segoe UI Variable, Segoe UI, sans-serif",
    "font_size_sm": 11,
    "font_size_md": 13,
    "font_size_lg": 15,
}

_RGBA_RE = re.compile(
    r"^rgba\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(0(?:\.\d+)?|1(?:\.0+)?)\s*\)$",
    re.IGNORECASE,
)
_THEME_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?$")
_REMOVED_THEME_IDS = {"mono_black", "mono_white"}
_THEME_COLOR_KEYS = {
    "background", "background_alt", "surface", "border", "text_primary",
    "text_secondary", "accent", "danger",
}
_REMOVED_THEME_COLOR_KEYS = {"accent_glow", "accent_alt", "success", "warning"}


def qcolor_from_hex(value: str, alpha: float | None = None) -> QColor:
    """Parse #RRGGBB, #RRGGBBAA, or rgba(r,g,b,a) into QColor."""
    text = str(value or "").strip()
    rgba_match = _RGBA_RE.fullmatch(text)
    if rgba_match:
        red, green, blue = (int(rgba_match.group(i)) for i in range(1, 4))
        opacity = float(rgba_match.group(4))
        if max(red, green, blue) <= 255:
            color = QColor(red, green, blue, round(opacity * 255))
        else:
            color = QColor()
    elif re.fullmatch(r"#[0-9a-fA-F]{8}", text):
        color = QColor(f"#{text[1:7]}")
        color.setAlpha(int(text[7:9], 16))
    else:
        color = QColor(text)
    if not color.isValid():
        color = QColor(DEFAULT_THEME["background"])
    if alpha is not None:
        color.setAlphaF(max(0.0, min(1.0, alpha)))
    return color


def relative_luminance(hex_color: str) -> float:
    """Compute WCAG relative luminance in [0.0, 1.0] for a hex color."""
    c = qcolor_from_hex(hex_color)
    channels = []
    for v in (c.redF(), c.greenF(), c.blueF()):
        channels.append(v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def contrast_ratio(foreground: str, background: str) -> float:
    """Return the WCAG contrast ratio for two theme color strings."""
    first = relative_luminance(foreground)
    second = relative_luminance(background)
    lighter, darker = max(first, second), min(first, second)
    return (lighter + 0.05) / (darker + 0.05)


def contrast_text_for(bg_hex: str) -> str:
    """Pick whichever of black or white has stronger contrast on a background."""
    return "#000000" if contrast_ratio("#000000", bg_hex) >= contrast_ratio(THEME_COLORS["text_primary"], bg_hex) else THEME_COLORS["text_primary"]


def qt_css_color(value: str) -> str:
    """Format a theme color with alpha for Qt stylesheets."""
    color = qcolor_from_hex(value)
    if color.alpha() == 255:
        return color.name().upper()
    return f"rgba({color.red()}, {color.green()}, {color.blue()}, {color.alpha()})"


class ThemeManager(QObject):
    """Loads themes/<name>.json and watches themes/ for live edits."""

    def __init__(
        self,
        themes_dir: Path,
        event_bus: EventBus,
        initial_theme: str = "default",
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.themes_dir = themes_dir
        self._bus = event_bus
        self.current_name: str = initial_theme
        self.data: dict[str, Any] = copy.deepcopy(DEFAULT_THEME)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(150)
        self._debounce.timeout.connect(self.reload)

        self._watcher = QFileSystemWatcher(self)
        self._watcher.directoryChanged.connect(self._on_fs_event)
        self._watcher.fileChanged.connect(self._on_fs_event)

        self.load_theme(initial_theme, emit=False)
        self._ensure_watched()

    def available_themes(self) -> list[str]:
        """List available theme names (stems of themes/*.json)."""
        if not self.themes_dir.exists():
            return ["default"]
        return sorted(
            p.stem
            for p in self.themes_dir.glob("*.json")
            if _THEME_ID_RE.fullmatch(p.stem) and p.stem not in _REMOVED_THEME_IDS
        ) or ["default"]

    def theme_label(self, name: str) -> str:
        """Return the display name for a theme ID, falling back to its filename."""
        if not _THEME_ID_RE.fullmatch(str(name)):
            return "Default"
        path = self.themes_dir / f"{name}.json"
        try:
            if path.stat().st_size > 256_000:
                return name.replace("_", " ").title()
            parsed = json.loads(path.read_text(encoding="utf-8"))
            label = parsed.get("name") if isinstance(parsed, dict) else None
            if isinstance(label, str) and label.strip():
                return label.strip()
        except Exception:
            pass
        return name.replace("_", " ").title()

    def load_theme(self, name: str, emit: bool = True) -> bool:
        """Load a named theme from themes/<name>.json."""
        candidate = str(name or "default")
        if candidate in _REMOVED_THEME_IDS:
            candidate = "default"
        if not _THEME_ID_RE.fullmatch(candidate):
            log.warning("Rejected invalid theme ID")
            candidate = "default"
        self.current_name = candidate
        target = self.themes_dir / f"{self.current_name}.json"
        if not target.exists():
            log.warning("Theme '%s' not found; using default fallback", self.current_name)
            target = self.themes_dir / "default.json"

        if not target.exists():
            self.data = copy.deepcopy(DEFAULT_THEME)
            if emit:
                self._bus.emit("theme_reloaded", self.data)
            return False

        try:
            if target.stat().st_size > 256_000:
                raise ValueError("Theme file exceeds the 256 KB limit")
            parsed = json.loads(target.read_text(encoding="utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("Theme JSON must be an object")
            self.data = self._validated_theme(parsed)
            self._ensure_watched()
            log.info("Loaded theme '%s' (%s)", self.current_name, self.data.get("name"))
            if emit:
                self._bus.emit("theme_reloaded", self.data)
            return True
        except Exception as exc:
            log.warning("Failed to parse theme '%s': %s; keeping previous/default", self.current_name, exc)
            if emit:
                self._bus.emit("theme_reloaded", self.data)
            return False

    def reload(self) -> None:
        """Reload the active theme from disk."""
        self.load_theme(self.current_name, emit=True)

    def color(self, key: str, alpha: float | None = None) -> QColor:
        """Return QColor for a theme color key."""
        return qcolor_from_hex(str(self.data.get(key, DEFAULT_THEME.get(key, THEME_COLORS["text_primary"]))), alpha)

    def is_light(self) -> bool:
        """Return True when the active theme uses a light background."""
        return relative_luminance(str(self.data.get("background", DEFAULT_THEME["background"]))) > 0.45

    def page_accents(self, page_id: str) -> tuple[str, str]:
        accent = self.data["accent"]
        if self.current_name == "prism" and page_id in PAGE_ACCENTS:
            first, second = PAGE_ACCENTS[page_id]
            return (accent if page_id == "media" else first), second
        return accent, accent

    def page_data(self, page_id: str) -> dict[str, Any]:
        """Derive local colors without changing the theme while two pages are visible."""
        if self.current_name != "prism" or page_id not in PAGE_ACCENTS:
            return self.data
        first, second = self.page_accents(page_id)
        primary = qcolor_from_hex(first)
        return {
            **self.data,
            "accent": first,
            "surface": blend_color(self.color("background"), primary, 0.13).name(),
            "border": blend_color(self.color("background"), primary, 0.28).name(),
            "background_alt": blend_color(self.color("background"), qcolor_from_hex(second), 0.075).name(),
            "text_secondary": blend_color(self.color("text_secondary"), primary, 0.19).name(),
        }

    def export_theme(self, dest: Path) -> None:
        """Export current theme JSON to a user-specified file."""
        atomic_write_text(dest, json.dumps(self.data, indent=2) + "\n")

    @staticmethod
    def _validated_theme(parsed: dict[str, Any]) -> dict[str, Any]:
        unknown = set(parsed) - set(DEFAULT_THEME) - _REMOVED_THEME_COLOR_KEYS
        if unknown:
            raise ValueError("Theme contains unsupported keys")
        merged = copy.deepcopy(DEFAULT_THEME)
        merged.update({key: value for key, value in parsed.items() if key in DEFAULT_THEME})
        name = merged.get("name")
        if not isinstance(name, str) or len(name) > 64 or any(ord(ch) < 32 for ch in name):
            raise ValueError("Theme name is invalid")
        for key in _THEME_COLOR_KEYS:
            value = merged.get(key)
            if not isinstance(value, str):
                raise ValueError(f"Theme color '{key}' must be text")
            if not (_HEX_COLOR_RE.fullmatch(value) or (key in {"background_alt", "surface", "border"} and _RGBA_RE.fullmatch(value))):
                raise ValueError(f"Theme color '{key}' must be a hex or supported RGBA color")
            rgba_match = _RGBA_RE.fullmatch(value)
            if rgba_match:
                components = [int(rgba_match.group(index)) for index in range(1, 4)]
                if max(components) > 255:
                    raise ValueError(f"Theme color '{key}' is invalid")
            elif not QColor(value).isValid():
                raise ValueError(f"Theme color '{key}' is invalid")
        opacity = merged.get("opacity")
        if isinstance(opacity, bool) or not isinstance(opacity, (int, float)) or not 0.5 <= opacity <= 1.0:
            raise ValueError("Theme opacity must be between 0.5 and 1.0")
        family = merged.get("font_family")
        if not isinstance(family, str) or not re.fullmatch(r"[A-Za-z0-9 ,._-]{1,80}", family):
            raise ValueError("Theme font family contains unsupported characters")
        for key in ("font_size_sm", "font_size_md", "font_size_lg"):
            value = merged.get(key)
            if isinstance(value, bool) or not isinstance(value, int) or not 8 <= value <= 32:
                raise ValueError(f"Theme {key} must be an integer between 8 and 32")
        return merged

    def import_theme(self, src: Path, name: str | None = None) -> str:
        """Import a theme JSON file into themes/ and return its theme ID."""
        if src.stat().st_size > 256_000:
            raise ValueError("Imported theme exceeds the 256 KB limit")
        parsed = json.loads(src.read_text(encoding="utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError("Imported theme must be a JSON object")
        theme_id = (name or src.stem).strip().replace(" ", "_").lower()
        if not _THEME_ID_RE.fullmatch(theme_id):
            raise ValueError("Theme name may use only letters, numbers, underscores, and hyphens")
        validated = self._validated_theme(parsed)
        self.themes_dir.mkdir(parents=True, exist_ok=True)
        out_path = self.themes_dir / f"{theme_id}.json"
        atomic_write_text(out_path, json.dumps(validated, indent=2) + "\n")
        return theme_id

    def build_widget_stylesheet(self, page_id: str = "") -> str:
        """Generate base Qt stylesheet for expanded module widgets."""
        data = self.page_data(page_id)
        d = {
            **data,
            **{key: qt_css_color(str(data[key])) for key in _THEME_COLOR_KEYS},
        }
        accent_css = qt_css_color(str(d["accent"]))
        accent = qcolor_from_hex(data["accent"])
        second = qcolor_from_hex(self.page_accents(page_id)[1])
        highlight = accent_css
        if accent != second:
            highlight = (f"qlineargradient(x1:0, y1:0, x2:1, y2:0.45, "
                         f"stop:0 {accent.name()}, stop:1 {second.name()})")
        danger = self.color("danger")
        danger_bg = f"rgba({danger.red()}, {danger.green()}, {danger.blue()}, 32)"
        danger_hover = f"rgba({danger.red()}, {danger.green()}, {danger.blue()}, 56)"
        primary_text = contrast_text_for(str(data["accent"]))
        hover_color = self.color("text_primary")
        hover_bg = f"rgba({hover_color.red()}, {hover_color.green()}, {hover_color.blue()}, 36)"
        active_bg = f"rgba({accent.red()}, {accent.green()}, {accent.blue()}, 46)"
        border_css = d["border"]
        selection_css = active_bg
        disabled_bg = d["background_alt"]
        hover_row = d["surface"]
        return f"""
        QWidget {{
            color: {d['text_primary']};
            font-family: {d['font_family']};
            font-size: {d['font_size_md']}px;
            background: transparent;
        }}
        QLabel[muted="true"] {{
            color: {d['text_secondary']};
            font-size: {d['font_size_sm']}px;
        }}
        QLabel#IslandTitle {{
            font-size: {int(d['font_size_lg']) + 1}px;
            font-weight: 600;
        }}
        QLabel#PageAccent {{
            color: {accent_css};
            font-weight: 600;
        }}
        QLabel#DateNumber {{
            color: {accent_css};
            font-size: 39px;
            font-weight: 600;
        }}
        QLabel#TrackTitle {{
            font-size: {int(d['font_size_lg']) + 2}px;
            font-weight: 600;
        }}
        QLabel#TimerDigits {{
            font-size: 34px;
            font-weight: 600;
        }}
        QToolTip {{
            background-color: {d['background']};
            color: {d['text_primary']};
            border: 1px solid {d['text_secondary']};
            border-radius: 6px;
            padding: 4px 8px;
            font-size: {d['font_size_sm']}px;
        }}
        QMenu {{
            background-color: {d['background']};
            border: 1px solid {hover_bg};
            padding: 5px;
        }}
        QMenu::item {{
            padding: 6px 22px;
            border-radius: 6px;
        }}
        QMenu::item:selected {{
            background-color: {hover_bg};
        }}
        QMenu::separator {{
            height: 1px;
            background: {hover_bg};
            margin: 4px 6px;
        }}
        QPushButton {{
            background-color: {d['surface']};
            color: {d['text_primary']};
            border: none;
            border-radius: 8px;
            padding: 4px 10px;
            font-weight: 500;
            outline: none;
        }}
        QPushButton:hover {{
            background-color: {hover_bg};
            color: {d['text_primary']};
        }}
        QPushButton:pressed {{
            background-color: {active_bg};
            color: {d['text_primary']};
        }}
        QPushButton:focus {{
            border: 1px solid {accent_css};
        }}
        QPushButton:checked {{
            background-color: {active_bg};
            color: {d['text_primary']};
            font-weight: 600;
        }}
        QPushButton:disabled {{
            background-color: {disabled_bg};
            color: {d['text_secondary']};
        }}
        QPushButton[flatHeader="true"] {{
            background-color: transparent;
            border: none;
            border-radius: 8px;
            padding: 0px;
        }}
        QPushButton[flatHeader="true"]:hover {{
            background-color: {d['surface']};
            color: {d['text_primary']};
        }}
        QPushButton[flatHeader="true"]:pressed {{
            background-color: {active_bg};
            color: {d['text_primary']};
        }}
        QPushButton[flatHeader="true"]:checked {{
            background-color: {danger_bg};
        }}
        QPushButton[destructive="true"]:enabled {{
            background-color: {danger_bg};
            color: {d['danger']};
        }}
        QPushButton[destructive="true"]:hover:enabled, QPushButton[flatHeader="true"]:checked:hover {{
            background-color: {danger_hover};
        }}
        QPushButton[destructive="true"]:pressed:enabled {{
            background-color: {d['danger']};
            color: {contrast_text_for(str(self.data["danger"]))};
        }}
        QPushButton[primary="true"]:enabled {{
            background: {highlight};
            color: {primary_text};
            font-weight: 600;
        }}
        QPushButton[primary="true"]:hover:enabled {{
            background: {accent.lighter(115).name()};
        }}
        QPushButton[primary="true"]:pressed:enabled {{
            background: {accent.darker(115).name()};
        }}
        QPushButton[transport="true"] {{
            padding: 0;
            border-radius: 16px;
        }}
        QPushButton[small="true"] {{
            padding: 0px 8px;
            font-size: {int(d['font_size_sm']) + 1}px;
            border-radius: 6px;
        }}
        QPushButton[small="true"]:checked:enabled {{
            background-color: {active_bg};
            border: 1px solid {accent_css};
            color: {d['text_primary']};
            padding: 0px 7px;
        }}
        QProgressBar {{
            background-color: {d['surface']};
            border: none;
            border-radius: 4px;
            text-align: center;
        }}
        QProgressBar::chunk {{
            background: {highlight};
            border-radius: 4px;
        }}
        QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
            background-color: {d['surface']};
            color: {d['text_primary']};
            border: 1px solid transparent;
            border-radius: 8px;
            padding: 4px 8px;
        }}
        QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
            background-color: {d['background_alt']};
            border: 1px solid {accent_css};
        }}
        QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {{
            background-color: {disabled_bg};
            color: {d['text_secondary']};
        }}
        QComboBox::drop-down {{
            border: none;
            width: 20px;
        }}
        QComboBox QAbstractItemView {{
            background-color: {d['background']};
            color: {d['text_primary']};
            border: none;
            border-radius: 8px;
            selection-background-color: {selection_css};
            selection-color: {d['text_primary']};
            padding: 4px;
            outline: none;
        }}
        QListWidget {{
            background-color: transparent;
            border: 1px solid transparent;
            border-radius: 7px;
            outline: none;
        }}
        QListWidget::item {{
            padding: 4px 8px;
            border-radius: 7px;
        }}
        QListWidget[embeddedRows="true"]::item {{
            padding: 0;
        }}
        QListWidget[embeddedRows="true"] QPushButton {{
            padding: 0;
            border-radius: 7px;
        }}
        QListWidget::item:hover {{
            background-color: {hover_row};
        }}
        QListWidget::item:selected {{
            background-color: {active_bg};
            color: {d['text_primary']};
        }}
        QListWidget:focus {{
            border-color: {border_css};
        }}
        QScrollBar:vertical {{
            width: 6px;
            background: transparent;
            margin: 2px 0;
        }}
        QScrollBar::handle:vertical {{
            background: {border_css};
            border-radius: 3px;
            min-height: 20px;
        }}
        QScrollBar::handle:vertical:hover {{
            background: {d['text_secondary']};
        }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
            height: 0px;
        }}
        QScrollBar:horizontal {{
            height: 6px;
            background: transparent;
            margin: 0 2px;
        }}
        QScrollBar::handle:horizontal {{
            background: {border_css};
            border-radius: 3px;
            min-width: 20px;
        }}
        QScrollBar::handle:horizontal:hover {{
            background: {d['text_secondary']};
        }}
        QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
            width: 0px;
        }}
        QSlider::groove:horizontal {{
            height: 5px;
            background: {d['surface']};
            border-radius: 3px;
        }}
        QSlider::sub-page:horizontal {{
            background: {accent_css};
            border-radius: 3px;
        }}
        QSlider::handle:horizontal {{
            background: {d['text_primary']};
            border: none;
            width: 13px;
            height: 13px;
            margin: -4px 0;
            border-radius: 7px;
        }}
        QSlider::handle:horizontal:hover {{
            background: {d['text_primary']};
        }}
        """

    def build_settings_stylesheet(self) -> str:
        """Generate cohesive Windows 11-inspired stylesheet for the Settings window."""
        d = {
            **self.data,
            **{key: qt_css_color(str(self.data[key])) for key in _THEME_COLOR_KEYS},
        }
        border_css = d["border"]
        card_bg = d["background_alt"]
        check_hover = d["surface"]
        base = self.build_widget_stylesheet()
        return base + f"""
        QWidget#SettingsRoot {{
            background-color: {d['background']};
        }}
        QWidget#SettingsRoot QPushButton {{
            border: 1px solid {border_css};
        }}
        QWidget#SettingsRoot QPushButton:hover {{
            border-color: {border_css};
        }}
        QWidget#SettingsRoot QLineEdit,
        QWidget#SettingsRoot QComboBox,
        QWidget#SettingsRoot QSpinBox,
        QWidget#SettingsRoot QDoubleSpinBox {{
            border: 1px solid {border_css};
        }}
        QWidget#SettingsRoot QLineEdit:focus,
        QWidget#SettingsRoot QComboBox:focus,
        QWidget#SettingsRoot QSpinBox:focus,
        QWidget#SettingsRoot QDoubleSpinBox:focus {{
            border: 1.5px solid {d['accent']};
        }}
        QFrame#HeaderBar, QFrame#FooterBar {{
            background-color: {card_bg};
            border: 1px solid {border_css};
            border-radius: 12px;
        }}
        QLabel#SettingsTitle {{
            font-size: {int(d['font_size_lg']) + 2}px;
            font-weight: 600;
            color: {d['text_primary']};
        }}
        QLabel#SectionDesc {{
            color: {d['text_secondary']};
            font-size: {d['font_size_sm']}px;
        }}
        QFrame#WelcomeHero {{
            background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                stop:0 {card_bg}, stop:0.64 {d['surface']}, stop:1 {d['background_alt']});
            border: 1px solid {border_css};
            border-radius: 16px;
        }}
        QLabel#WelcomeKicker {{
            color: {d['accent']};
            font-size: {d['font_size_sm']}px;
            font-weight: 700;
            letter-spacing: 1px;
        }}
        QLabel#WelcomeHeroTitle {{
            color: {d['text_primary']};
            font-size: {int(d['font_size_lg']) + 5}px;
            font-weight: 600;
        }}
        QPushButton#WelcomeCard {{
            background-color: {card_bg};
            color: {d['text_primary']};
            border: 1px solid {border_css};
            border-radius: 13px;
            text-align: left;
            padding: 0px;
        }}
        QPushButton#WelcomeCard:hover {{
            background-color: {d['surface']};
            border-color: {border_css};
            color: {d['text_primary']};
        }}
        QPushButton#WelcomeCard:pressed {{
            background-color: {d['surface']};
            border-color: {border_css};
        }}
        QGroupBox {{
            background-color: {card_bg};
            border: 1px solid {border_css};
            border-radius: 12px;
            margin-top: 10px;
            padding: 14px 12px 12px 12px;
            font-weight: 600;
            color: {d['text_primary']};
        }}
        QGroupBox::title {{
            subcontrol-origin: margin;
            subcontrol-position: top left;
            left: 12px;
            padding: 0 6px;
            background-color: {d['background']};
            border-radius: 4px;
            color: {d['text_primary']};
        }}
        QTabWidget::pane {{
            border: none;
            background: transparent;
            margin-top: 6px;
        }}
        QTabBar {{
            background: transparent;
        }}
        QTabBar::tab {{
            background-color: {card_bg};
            color: {d['text_secondary']};
            border: 1px solid {border_css};
            border-radius: 9px;
            padding: 7px 6px;
            margin-right: 4px;
            font-weight: 500;
        }}
        QTabBar::tab:hover {{
            background-color: {d['surface']};
            color: {d['text_primary']};
            border-color: {border_css};
        }}
        QTabBar::tab:selected {{
            background-color: {d['surface']};
            border-color: {d['accent']};
            color: {d['text_primary']};
            font-weight: 600;
        }}
        QCheckBox {{
            spacing: 8px;
            color: {d['text_primary']};
        }}
        QCheckBox:disabled {{
            color: {d['text_secondary']};
        }}
        QCheckBox::indicator {{
            width: 17px;
            height: 17px;
            border-radius: 5px;
            border: 1.5px solid {border_css};
            background-color: {d['surface']};
        }}
        QCheckBox::indicator:hover {{
            border-color: {border_css};
            background-color: {check_hover};
        }}
        QCheckBox::indicator:checked {{
            background-color: {d['accent']};
            border-color: {d['accent']};
        }}
        QCheckBox:focus {{
            color: {d['text_primary']};
        }}
        QPushButton[primary="true"] {{
            font-weight: 600;
            padding: 6px 16px;
        }}
        QPushButton[subtle="true"] {{
            background-color: transparent;
            border-color: {border_css};
            color: {d['text_secondary']};
            padding: 6px 14px;
        }}
        QPushButton[subtle="true"]:hover {{
            background-color: {d['surface']};
            color: {d['text_primary']};
        }}
        QScrollArea {{
            background: transparent;
            border: none;
        }}
        QScrollArea > QWidget > QWidget {{
            background: transparent;
        }}
        QListWidget#ModulesList {{
            background-color: {d['surface']};
            border: 1px solid {border_css};
            border-radius: 10px;
            padding: 4px;
        }}
        """

    def _ensure_watched(self) -> None:
        if self.themes_dir.exists() and str(self.themes_dir) not in self._watcher.directories():
            self._watcher.addPath(str(self.themes_dir))
        active_file = self.themes_dir / f"{self.current_name}.json"
        if active_file.exists() and str(active_file) not in self._watcher.files():
            self._watcher.addPath(str(active_file))

    def _on_fs_event(self, _path: str) -> None:
        self._ensure_watched()
        self._debounce.start()
