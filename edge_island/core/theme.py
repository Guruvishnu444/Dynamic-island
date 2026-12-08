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

log = get_logger("theme")

DEFAULT_THEME: dict[str, Any] = {
    "name": "Matte Crimson",
    "background": "#0A0A0A",
    "background_alt": "#161616",
    "surface": "#1C1C1C",
    "border": "#222222",
    "text_primary": "#FFFFFF",
    "text_secondary": "#8E8E93",
    "accent": "#FF2A4B",
    "accent_glow": "rgba(255, 42, 75, 0.25)",
    "accent_alt": "#FF647B",
    "success": "#22C55E",
    "warning": "#FF9F0A",
    "danger": "#FF2A4B",
    "opacity": 0.96,
    "font_family": "Segoe UI Variable, Segoe UI, sans-serif",
    "font_size_sm": 11,
    "font_size_md": 13,
    "font_size_lg": 15,
}


_RGBA_RE = re.compile(
    r"^rgba\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(0(?:\.\d+)?|1(?:\.0+)?)\s*\)$",
    re.IGNORECASE,
)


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
        color = QColor("#0E1015")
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
    return "#000000" if contrast_ratio("#000000", bg_hex) >= contrast_ratio("#FFFFFF", bg_hex) else "#FFFFFF"


def qt_css_color(value: str) -> str:
    """Format a theme color with alpha for Qt stylesheets."""
    color = qcolor_from_hex(value)
    if color.alpha() == 255:
        return color.name().upper()
    return f"rgba({color.red()}, {color.green()}, {color.blue()}, {color.alphaF():.3f})"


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
        return sorted(p.stem for p in self.themes_dir.glob("*.json"))

    def theme_label(self, name: str) -> str:
        """Return the display name for a theme ID, falling back to its filename."""
        path = self.themes_dir / f"{name}.json"
        try:
            parsed = json.loads(path.read_text(encoding="utf-8"))
            label = parsed.get("name") if isinstance(parsed, dict) else None
            if isinstance(label, str) and label.strip():
                return label.strip()
        except Exception:
            pass
        return name.replace("_", " ").title()

    def load_theme(self, name: str, emit: bool = True) -> bool:
        """Load a named theme from themes/<name>.json."""
        self.current_name = name or "default"
        target = self.themes_dir / f"{self.current_name}.json"
        if not target.exists():
            log.warning("Theme '%s' not found at %s; using default fallback", name, target)
            target = self.themes_dir / "default.json"

        if not target.exists():
            self.data = copy.deepcopy(DEFAULT_THEME)
            if emit:
                self._bus.emit("theme_reloaded", self.data)
            return False

        try:
            parsed = json.loads(target.read_text(encoding="utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("Theme JSON must be an object")
            merged = copy.deepcopy(DEFAULT_THEME)
            merged.update(parsed)
            self.data = merged
            self._ensure_watched()
            log.info("Loaded theme '%s' (%s)", self.current_name, self.data.get("name"))
            if emit:
                self._bus.emit("theme_reloaded", self.data)
            return True
        except Exception as exc:
            log.warning("Failed to parse theme '%s': %s; keeping previous/default", name, exc)
            if emit:
                self._bus.emit("theme_reloaded", self.data)
            return False

    def reload(self) -> None:
        """Reload the active theme from disk."""
        self.load_theme(self.current_name, emit=True)

    def color(self, key: str, alpha: float | None = None) -> QColor:
        """Return QColor for a theme color key."""
        return qcolor_from_hex(str(self.data.get(key, DEFAULT_THEME.get(key, "#FFFFFF"))), alpha)

    def is_light(self) -> bool:
        """Return True when the active theme uses a light background."""
        return relative_luminance(str(self.data.get("background", "#0E1015"))) > 0.45

    def export_theme(self, dest: Path) -> None:
        """Export current theme JSON to a user-specified file."""
        dest.write_text(json.dumps(self.data, indent=2) + "\n", encoding="utf-8")

    def import_theme(self, src: Path, name: str | None = None) -> str:
        """Import a theme JSON file into themes/ and return its theme ID."""
        parsed = json.loads(src.read_text(encoding="utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError("Imported theme must be a JSON object")
        theme_id = (name or src.stem).strip().replace(" ", "_").lower()
        self.themes_dir.mkdir(parents=True, exist_ok=True)
        out_path = self.themes_dir / f"{theme_id}.json"
        out_path.write_text(json.dumps(parsed, indent=2) + "\n", encoding="utf-8")
        return theme_id

    def build_widget_stylesheet(self) -> str:
        """Generate base Qt stylesheet for expanded module widgets."""
        d = self.data
        accent_css = qt_css_color(str(d["accent"]))
        accent_fg = contrast_text_for(str(d["accent"]))
        accent_alt_css = qt_css_color(str(d["accent_alt"]))
        accent_alt_fg = contrast_text_for(str(d["accent_alt"]))
        selection = qcolor_from_hex(str(d["accent"]))
        selection.setAlphaF(0.35)
        selection_css = f"rgba({selection.red()}, {selection.green()}, {selection.blue()}, {selection.alphaF():.3f})"
        is_light = self.is_light()
        disabled_bg = "rgba(0, 0, 0, 0.05)" if is_light else "rgba(255, 255, 255, 0.05)"
        hover_row = "rgba(0, 0, 0, 0.06)" if is_light else "rgba(255, 255, 255, 0.07)"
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
        QToolTip {{
            background-color: {d['background_alt']};
            color: {d['text_primary']};
            border: none;
            border-radius: 6px;
            padding: 4px 8px;
            font-size: {d['font_size_sm']}px;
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
            background-color: {accent_css};
            color: {accent_fg};
        }}
        QPushButton:pressed {{
            background-color: {accent_alt_css};
            color: {accent_alt_fg};
        }}
        QPushButton:focus-visible {{
            background-color: {d['background_alt']};
        }}
        QPushButton:checked {{
            background-color: {accent_css};
            color: {accent_fg};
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
            background-color: {d['accent']};
            color: {accent_fg};
        }}
        QProgressBar {{
            background-color: {d['surface']};
            border: none;
            border-radius: 4px;
            text-align: center;
        }}
        QProgressBar::chunk {{
            background-color: {accent_css};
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
            border: 1px solid {d['accent']};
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
            background-color: {d['background_alt']};
            color: {d['text_primary']};
            border: none;
            border-radius: 8px;
            selection-background-color: {selection_css};
            selection-color: {accent_fg};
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
        QListWidget::item:hover {{
            background-color: {hover_row};
        }}
        QListWidget::item:selected {{
            background-color: {d['surface']};
            color: {d['text_primary']};
        }}
        QListWidget:focus {{
            border-color: {d['accent']};
        }}
        QScrollBar:vertical {{
            width: 6px;
            background: transparent;
            margin: 2px 0;
        }}
        QScrollBar::handle:vertical {{
            background: {d['border']};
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
            background: {d['border']};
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
            background: {accent_css};
        }}
        """

    def build_settings_stylesheet(self) -> str:
        """Generate cohesive Windows 11-inspired stylesheet for the Settings window."""
        d = self.data
        accent_fg = contrast_text_for(str(d["accent"]))
        is_light = self.is_light()
        card_bg = d["background_alt"]
        check_hover = d["border"]
        base = self.build_widget_stylesheet()
        return base + f"""
        QWidget#SettingsRoot {{
            background-color: {d['background']};
        }}
        QWidget#SettingsRoot QPushButton {{
            border: 1px solid {d['border']};
        }}
        QWidget#SettingsRoot QPushButton:hover {{
            border-color: {d['accent']};
        }}
        QWidget#SettingsRoot QLineEdit,
        QWidget#SettingsRoot QComboBox,
        QWidget#SettingsRoot QSpinBox,
        QWidget#SettingsRoot QDoubleSpinBox {{
            border: 1px solid {d['border']};
        }}
        QWidget#SettingsRoot QLineEdit:focus,
        QWidget#SettingsRoot QComboBox:focus,
        QWidget#SettingsRoot QSpinBox:focus,
        QWidget#SettingsRoot QDoubleSpinBox:focus {{
            border: 1.5px solid {d['accent']};
        }}
        QFrame#HeaderBar, QFrame#FooterBar {{
            background-color: {card_bg};
            border: 1px solid {d['border']};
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
        QGroupBox {{
            background-color: {card_bg};
            border: 1px solid {d['border']};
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
            border: 1px solid {d['border']};
            border-radius: 9px;
            padding: 7px 14px;
            margin-right: 6px;
            font-weight: 500;
        }}
        QTabBar::tab:hover {{
            background-color: {d['surface']};
            color: {d['text_primary']};
        }}
        QTabBar::tab:selected {{
            background-color: {d['accent']};
            border-color: {d['accent']};
            color: {accent_fg};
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
            border: 1.5px solid {d['border']};
            background-color: {d['surface']};
        }}
        QCheckBox::indicator:hover {{
            border-color: {d['accent']};
            background-color: {check_hover if is_light else d['surface']};
        }}
        QCheckBox::indicator:checked {{
            background-color: {d['accent']};
            border-color: {d['accent']};
        }}
        QCheckBox:focus {{
            color: {d['accent']};
        }}
        QPushButton[primary="true"] {{
            background-color: {d['accent']};
            border-color: {d['accent']};
            color: {accent_fg};
            font-weight: 600;
            padding: 6px 16px;
        }}
        QPushButton[primary="true"]:hover {{
            background-color: {d['accent_alt']};
            border-color: {d['accent_alt']};
            color: {contrast_text_for(str(d['accent_alt']))};
        }}
        QPushButton[subtle="true"] {{
            background-color: transparent;
            border-color: {d['border']};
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
            border: 1px solid {d['border']};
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
