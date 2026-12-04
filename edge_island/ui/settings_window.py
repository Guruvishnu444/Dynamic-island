"""Settings UI with live preview, module ordering, theme import/export, and auto-start."""

from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
from typing import Any, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from edge_island.core.config import ConfigManager, DEFAULT_CONFIG, VALID_DOCK_SIDES, VALID_EASINGS
from edge_island.core.event_bus import EventBus
from edge_island.core.module_loader import ModuleLoader
from edge_island.core.theme import ThemeManager
from edge_island.core.winutil import get_app_dir, get_auto_start, set_auto_start
from edge_island.ui.widgets.color_button import ColorSwatchButton, PillPreviewWidget


def _startup_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    run_ps1 = get_app_dir() / "run.ps1"
    if run_ps1.exists():
        return f'powershell.exe -WindowStyle Hidden -ExecutionPolicy Bypass -File "{run_ps1}"'
    main_py = str(get_app_dir() / "main.py")
    return f'"{sys.executable}" "{main_py}"'


class SettingsWindow(QWidget):
    """Comprehensive live-preview settings window writing directly to config.json & themes."""

    def __init__(
        self,
        config: ConfigManager,
        theme: ThemeManager,
        event_bus: EventBus,
        loader: Optional[ModuleLoader] = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._theme = theme
        self._bus = event_bus
        self._loader = loader
        self._loading = False

        self.setObjectName("SettingsRoot")
        self.setWindowTitle("Edge Island Settings")
        self.resize(640, 660)
        self.setMinimumSize(500, 440)

        self._status_clear_timer = QTimer(self)
        self._status_clear_timer.setSingleShot(True)
        self._status_clear_timer.setInterval(2600)
        self._status_clear_timer.timeout.connect(lambda: self._status_lbl.setText(""))

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        # Header bar
        header_bar = QFrame(self)
        header_bar.setObjectName("HeaderBar")
        hbar_lay = QHBoxLayout(header_bar)
        hbar_lay.setContentsMargins(14, 10, 14, 10)
        hbar_lay.setSpacing(10)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_lbl = QLabel("Edge Island Settings", header_bar)
        title_lbl.setObjectName("SettingsTitle")
        sub_lbl = QLabel(
            "Configure screen-edge placement, themes, modules, and global shortcuts.",
            header_bar,
        )
        sub_lbl.setObjectName("SectionDesc")
        title_col.addWidget(title_lbl)
        title_col.addWidget(sub_lbl)

        self._theme_badge = QLabel("", header_bar)
        self._theme_badge.setProperty("muted", True)
        self._theme_badge.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        hbar_lay.addLayout(title_col, 1)
        hbar_lay.addWidget(self._theme_badge)
        root.addWidget(header_bar)

        # Live preview card
        self._preview = PillPreviewWidget(self)
        root.addWidget(self._preview)

        # Tabbed settings pages (each wrapped in a clean scroll area)
        self._tabs = QTabWidget(self)
        self._tabs.addTab(self._wrap_scroll(self._build_general_tab()), "General & Shell")
        self._tabs.addTab(self._wrap_scroll(self._build_appearance_tab()), "Appearance & Sizes")
        self._tabs.addTab(self._wrap_scroll(self._build_modules_tab()), "Modules & Opt-In")
        self._tabs.addTab(self._wrap_scroll(self._build_hotkeys_tab()), "Hotkeys")
        root.addWidget(self._tabs, 1)

        # Footer action bar
        footer_bar = QFrame(self)
        footer_bar.setObjectName("FooterBar")
        footer = QHBoxLayout(footer_bar)
        footer.setContentsMargins(12, 10, 12, 10)
        footer.setSpacing(8)

        reset_btn = QPushButton("Reset Defaults", footer_bar)
        reset_btn.setProperty("subtle", True)
        reset_btn.setToolTip("Restore all settings in config.json to default values")
        reset_btn.clicked.connect(self._reset_defaults)

        self._status_lbl = QLabel("", footer_bar)
        self._status_lbl.setObjectName("SectionDesc")

        apply_btn = QPushButton("Save & Apply", footer_bar)
        apply_btn.setProperty("primary", True)
        apply_btn.setDefault(True)
        apply_btn.setToolTip("Write changes to config.json and apply immediately")
        apply_btn.clicked.connect(self._apply_and_save)

        close_btn = QPushButton("Close", footer_bar)
        close_btn.setToolTip("Close settings window without discarding saved settings")
        close_btn.clicked.connect(self.hide)

        footer.addWidget(reset_btn)
        footer.addWidget(self._status_lbl, 1)
        footer.addWidget(apply_btn)
        footer.addWidget(close_btn)
        root.addWidget(footer_bar)

        self._bus.subscribe("theme_reloaded", self._on_theme_reloaded)
        self._apply_theme_styles()
        self._load_from_config()

    @staticmethod
    def _wrap_scroll(content: QWidget) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(content)
        return scroll

    @staticmethod
    def _configured_form(parent: QWidget) -> QFormLayout:
        form = QFormLayout(parent)
        form.setContentsMargins(6, 6, 6, 6)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        return form

    def _build_general_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(2, 4, 6, 8)
        layout.setSpacing(12)

        # Placement group
        place_box = QGroupBox("Display & Edge Placement", w)
        place_form = self._configured_form(place_box)

        self._monitor_box = QComboBox()
        self._monitor_box.setToolTip("Select which display shows the island")
        for idx, scr in enumerate(QApplication.screens()):
            g = scr.geometry()
            self._monitor_box.addItem(
                f"Monitor {idx}: {scr.name()} ({g.width()}×{g.height()})", idx
            )

        self._dock_box = QComboBox()
        self._dock_box.addItems(list(VALID_DOCK_SIDES))
        self._dock_box.setToolTip("Screen edge where the island rests and reveals")

        self._notch_chk = QCheckBox("Merge into screen edge (Notch style)")
        self._notch_chk.setToolTip("Flatten the docked edge so the island merges flush with the bezel")
        self._notch_chk.toggled.connect(self._update_preview)
        self._notch_chk.toggled.connect(self._sync_dependent_states)

        self._edge_offset_spin = QSpinBox()
        self._edge_offset_spin.setRange(0, 120)
        self._edge_offset_spin.setSuffix(" px")
        self._edge_offset_spin.setToolTip("Gap from the screen edge when not using Notch style")

        place_form.addRow("Monitor:", self._monitor_box)
        place_form.addRow("Dock Side:", self._dock_box)
        place_form.addRow("", self._notch_chk)
        place_form.addRow("Edge Offset:", self._edge_offset_spin)
        layout.addWidget(place_box)

        # Interaction group
        beh_box = QGroupBox("Hover, Edge Reveal & Input", w)
        beh_form = self._configured_form(beh_box)

        self._hover_chk = QCheckBox("Expand on hover")
        self._hover_chk.setToolTip("Automatically expand the island after hovering over the pill")
        self._hover_chk.toggled.connect(self._sync_dependent_states)

        self._hover_delay = QSpinBox()
        self._hover_delay.setRange(0, 2000)
        self._hover_delay.setSuffix(" ms")
        self._hover_delay.setToolTip("Delay before expanding on hover")

        self._collapse_delay = QSpinBox()
        self._collapse_delay.setRange(50, 3000)
        self._collapse_delay.setSuffix(" ms")
        self._collapse_delay.setToolTip("Delay before collapsing after the cursor leaves")

        self._edge_hide_chk = QCheckBox("Collapse to slim edge line when idle")
        self._edge_hide_chk.setToolTip(
            "Keep a slim glowing line on the screen edge when idle; touch or click it to pop open the island"
        )

        self._scroll_vol_chk = QCheckBox("Scroll wheel over pill adjusts volume")
        self._scroll_vol_chk.setToolTip("Use mouse wheel directly on the pill to change master volume")

        self._mid_click_chk = QCheckBox("Middle-click toggles play/pause")
        self._mid_click_chk.setToolTip("Middle-click the pill to toggle active media playback")

        self._mascot_chk = QCheckBox("Show buddy character on left side of island")
        self._mascot_chk.setToolTip(
            "Display the animated round buddy face on the left of the pill across idle, compact, and expanded states"
        )
        self._mascot_chk.toggled.connect(self._on_mascot_chk_toggled)

        beh_form.addRow("", self._hover_chk)
        beh_form.addRow("Hover Delay:", self._hover_delay)
        beh_form.addRow("Collapse Delay:", self._collapse_delay)
        beh_form.addRow("", self._edge_hide_chk)
        beh_form.addRow("", self._scroll_vol_chk)
        beh_form.addRow("", self._mid_click_chk)
        beh_form.addRow("", self._mascot_chk)
        layout.addWidget(beh_box)

        # Fullscreen & startup group
        sys_box = QGroupBox("Fullscreen & Startup", w)
        sys_form = self._configured_form(sys_box)

        self._autohide_chk = QCheckBox("Auto-hide in fullscreen apps/games")
        self._autohide_chk.setToolTip("Automatically suppress the island when a fullscreen app or game is active")
        self._autohide_chk.toggled.connect(self._sync_dependent_states)

        self._autohide_mode = QComboBox()
        self._autohide_mode.addItems(["hide", "minimal"])
        self._autohide_mode.setToolTip("Choose whether fullscreen apps hide the island completely or keep it minimal")

        self._autostart_chk = QCheckBox("Start Edge Island with Windows (HKCU Run)")
        self._autostart_chk.setToolTip("Register Edge Island in your Windows user startup Run key")

        sys_form.addRow("", self._autohide_chk)
        sys_form.addRow("Auto-Hide Mode:", self._autohide_mode)
        sys_form.addRow("", self._autostart_chk)
        layout.addWidget(sys_box)

        layout.addStretch(1)
        return w

    def _build_appearance_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(2, 4, 6, 8)
        layout.setSpacing(12)

        # Theme & Colors group
        theme_box = QGroupBox("Theme & Color Palette", w)
        theme_form = self._configured_form(theme_box)

        theme_row = QHBoxLayout()
        theme_row.setSpacing(8)
        self._theme_box = QComboBox()
        self._theme_box.setToolTip("Select a theme from themes/*.json")
        self._theme_box.currentTextChanged.connect(self._on_theme_selected)
        imp_btn = QPushButton("Import...")
        imp_btn.setToolTip("Import a theme JSON file into themes/")
        imp_btn.clicked.connect(self._import_theme)
        exp_btn = QPushButton("Export...")
        exp_btn.setToolTip("Export the active theme to a JSON file")
        exp_btn.clicked.connect(self._export_theme)
        theme_row.addWidget(self._theme_box, 1)
        theme_row.addWidget(imp_btn)
        theme_row.addWidget(exp_btn)
        theme_form.addRow("Active Theme:", theme_row)

        self._bg_swatch = ColorSwatchButton(tooltip="Primary pill background color")
        self._border_swatch = ColorSwatchButton(tooltip="Pill outline border color")
        self._accent_swatch = ColorSwatchButton(tooltip="Primary accent color for buttons, sliders, and dot")
        self._text_swatch = ColorSwatchButton(tooltip="Primary foreground text color")
        self._glow_swatch = ColorSwatchButton(tooltip="Ambient halo / glow color")
        for sw in (
            self._bg_swatch,
            self._border_swatch,
            self._accent_swatch,
            self._text_swatch,
            self._glow_swatch,
        ):
            sw.color_changed.connect(lambda _c: self._update_preview())

        palette_grid = QWidget()
        pgrid = QGridLayout(palette_grid)
        pgrid.setContentsMargins(0, 2, 0, 2)
        pgrid.setHorizontalSpacing(10)
        pgrid.setVerticalSpacing(8)
        pgrid.addWidget(QLabel("Background"), 0, 0)
        pgrid.addWidget(self._bg_swatch, 0, 1)
        pgrid.addWidget(QLabel("Border"), 0, 2)
        pgrid.addWidget(self._border_swatch, 0, 3)
        pgrid.addWidget(QLabel("Accent"), 0, 4)
        pgrid.addWidget(self._accent_swatch, 0, 5)
        pgrid.addWidget(QLabel("Text"), 1, 0)
        pgrid.addWidget(self._text_swatch, 1, 1)
        pgrid.addWidget(QLabel("Glow"), 1, 2)
        pgrid.addWidget(self._glow_swatch, 1, 3)
        pgrid.setColumnStretch(6, 1)
        theme_form.addRow("Colors:", palette_grid)
        layout.addWidget(theme_box)

        # Sizes & shape group
        size_box = QGroupBox("Dimensions & Shape", w)
        size_form = self._configured_form(size_box)

        self._idle_w = self._spin(60, 600)
        self._idle_h = self._spin(20, 120)
        self._compact_w = self._spin(140, 800)
        self._compact_h = self._spin(28, 160)
        self._exp_w = self._spin(240, 1000)
        self._exp_h = self._spin(120, 700)
        self._radius_spin = self._spin(4, 48)
        self._radius_spin.setToolTip("Rounded corner radius for the floating pill")
        self._radius_spin.valueChanged.connect(self._update_preview)

        size_form.addRow("Idle Size (W × H):", self._pair(self._idle_w, self._idle_h))
        size_form.addRow("Compact Size (W × H):", self._pair(self._compact_w, self._compact_h))
        size_form.addRow("Expanded Size (W × H):", self._pair(self._exp_w, self._exp_h))
        size_form.addRow("Corner Radius:", self._radius_spin)
        layout.addWidget(size_box)

        # Motion & glow group
        anim_box = QGroupBox("Motion & Shadow", w)
        anim_form = self._configured_form(anim_box)

        self._anim_dur = self._spin(50, 1500, " ms")
        self._anim_dur.setToolTip("Duration of expand and reveal transitions")
        self._easing_box = QComboBox()
        self._easing_box.addItems(list(VALID_EASINGS))
        self._easing_box.setToolTip("Easing curve used when expanding or revealing the island")
        self._glow_chk = QCheckBox("Enable ambient glow & elevation shadow")
        self._glow_chk.toggled.connect(self._update_preview)

        anim_form.addRow("Animation Speed:", self._anim_dur)
        anim_form.addRow("Easing Curve:", self._easing_box)
        anim_form.addRow("", self._glow_chk)
        layout.addWidget(anim_box)

        layout.addStretch(1)
        return w

    def _build_modules_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(2, 4, 6, 8)
        layout.setSpacing(12)

        mod_box = QGroupBox("Enabled Modules & Page Order", w)
        mod_lay = QVBoxLayout(mod_box)
        mod_lay.setSpacing(8)

        hint = QLabel("Check modules to enable them and arrange the order of expanded pages.")
        hint.setObjectName("SectionDesc")
        hint.setWordWrap(True)
        mod_lay.addWidget(hint)

        mid_row = QHBoxLayout()
        mid_row.setSpacing(10)
        self._mod_list = QListWidget()
        self._mod_list.setObjectName("ModulesList")
        self._mod_list.setMinimumHeight(210)
        self._mod_list.setAlternatingRowColors(False)
        self._mod_list.itemChanged.connect(self._on_mod_item_changed)
        mid_row.addWidget(self._mod_list, 1)

        btns = QVBoxLayout()
        btns.setSpacing(6)
        up_b = QPushButton("Move Up")
        up_b.setToolTip("Move selected module earlier in the page order")
        up_b.clicked.connect(lambda: self._move_module(-1))
        dn_b = QPushButton("Move Down")
        dn_b.setToolTip("Move selected module later in the page order")
        dn_b.clicked.connect(lambda: self._move_module(1))
        btns.addWidget(up_b)
        btns.addWidget(dn_b)
        btns.addStretch(1)
        mid_row.addLayout(btns)
        mod_lay.addLayout(mid_row)
        layout.addWidget(mod_box)

        net_box = QGroupBox("Optional Online Services (Off by Default)", w)
        net_form = self._configured_form(net_box)

        self._lyrics_net_chk = QCheckBox("Allow LRCLIB online lyrics lookup")
        self._lyrics_net_chk.setToolTip("Fetch synced lyrics from lrclib.net when not cached locally")
        self._weather_net_chk = QCheckBox("Allow Open-Meteo online weather")
        self._weather_net_chk.setToolTip("Fetch weather forecasts from api.open-meteo.com without an API key")
        self._weather_net_chk.toggled.connect(self._sync_dependent_states)

        self._weather_city = QLineEdit()
        self._weather_city.setPlaceholderText("e.g. Bengaluru")
        self._weather_lat = QDoubleSpinBox()
        self._weather_lat.setRange(-90.0, 90.0)
        self._weather_lat.setDecimals(4)
        self._weather_lon = QDoubleSpinBox()
        self._weather_lon.setRange(-180.0, 180.0)
        self._weather_lon.setDecimals(4)

        net_form.addRow("", self._lyrics_net_chk)
        net_form.addRow("", self._weather_net_chk)
        net_form.addRow("Weather City:", self._weather_city)
        net_form.addRow("Latitude / Longitude:", self._pair(self._weather_lat, self._weather_lon))
        layout.addWidget(net_box)

        layout.addStretch(1)
        return w

    def _build_hotkeys_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(2, 4, 6, 8)
        layout.setSpacing(12)

        hk_box = QGroupBox("Global Windows Hotkeys", w)
        form = self._configured_form(hk_box)
        self._hotkey_edits: dict[str, QLineEdit] = {}
        labels = {
            "toggle_island": ("Toggle Island:", "Show, reveal, or hide the island"),
            "play_pause": ("Play / Pause:", "Toggle playback on the active media session"),
            "next_track": ("Next Track:", "Skip to the next media track"),
            "prev_track": ("Previous Track:", "Return to the previous media track"),
            "volume_up": ("Volume Up:", "Increase master volume by one scroll step"),
            "volume_down": ("Volume Down:", "Decrease master volume by one scroll step"),
        }
        for key, (lbl, tip) in labels.items():
            edit = QLineEdit()
            edit.setPlaceholderText("e.g. Ctrl+Alt+P")
            edit.setToolTip(tip)
            self._hotkey_edits[key] = edit
            form.addRow(lbl, edit)

        hint = QLabel(
            "Use combinations like Ctrl+Alt+I, Ctrl+Shift+Space, or Win+Shift+M. Leave blank to disable."
        )
        hint.setObjectName("SectionDesc")
        hint.setWordWrap(True)
        form.addRow("", hint)
        layout.addWidget(hk_box)
        layout.addStretch(1)
        return w

    @staticmethod
    def _spin(mn: int, mx: int, suffix: str = " px") -> QSpinBox:
        s = QSpinBox()
        s.setRange(mn, mx)
        s.setSuffix(suffix)
        return s

    @staticmethod
    def _pair(a: QWidget, b: QWidget) -> QWidget:
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        lay.addWidget(a, 1)
        lay.addWidget(b, 1)
        return row

    def _sync_dependent_states(self) -> None:
        self._edge_offset_spin.setEnabled(not self._notch_chk.isChecked())
        self._hover_delay.setEnabled(self._hover_chk.isChecked())
        self._autohide_mode.setEnabled(self._autohide_chk.isChecked())
        weather_on = self._weather_net_chk.isChecked()
        self._weather_city.setEnabled(weather_on)
        self._weather_lat.setEnabled(weather_on)
        self._weather_lon.setEnabled(weather_on)

    def _apply_theme_styles(self) -> None:
        self.setStyleSheet(self._theme.build_settings_stylesheet())
        t = self._theme.data
        self._theme_badge.setText(f"Theme: {t.get('name', self._theme.current_name)}")
        border_hex = str(t.get("border", "#30374A"))
        accent_hex = str(t.get("accent", "#5B8CFF"))
        for sw in (
            self._bg_swatch,
            self._border_swatch,
            self._accent_swatch,
            self._text_swatch,
            self._glow_swatch,
        ):
            sw.set_chrome_colors(border_hex, accent_hex)

    def _on_theme_reloaded(self, _event: str, _data: Any) -> None:
        self._apply_theme_styles()
        self._load_theme_swatches()
        self._update_preview()

    def _load_from_config(self) -> None:
        self._loading = True
        try:
            cfg = self._config.data
            gen = cfg["general"]
            mon_idx = int(gen.get("monitor", 0))
            if 0 <= mon_idx < self._monitor_box.count():
                self._monitor_box.setCurrentIndex(mon_idx)
            self._dock_box.setCurrentText(str(gen.get("dock_side", "top")))
            self._notch_chk.setChecked(bool(gen.get("notch_style", False)))
            self._edge_offset_spin.setValue(int(gen.get("edge_offset", 8)))

            beh = cfg["behavior"]
            self._hover_chk.setChecked(bool(beh.get("hover_expand", True)))
            self._hover_delay.setValue(int(beh.get("hover_delay_ms", 200)))
            self._collapse_delay.setValue(int(beh.get("collapse_delay_ms", 380)))
            self._scroll_vol_chk.setChecked(bool(beh.get("scroll_volume", True)))
            self._mid_click_chk.setChecked(bool(beh.get("middle_click_play_pause", True)))
            self._edge_hide_chk.setChecked(bool(beh.get("edge_hide_when_idle", True)))
            self._autohide_chk.setChecked(bool(beh.get("auto_hide_fullscreen", True)))
            self._autohide_mode.setCurrentText(str(beh.get("auto_hide_mode", "hide")))
            self._autostart_chk.setChecked(bool(gen.get("auto_start", False)) or get_auto_start())

            self._theme_box.blockSignals(True)
            self._theme_box.clear()
            self._theme_box.addItems(self._theme.available_themes())
            self._theme_box.setCurrentText(str(gen.get("theme", "default")))
            self._theme_box.blockSignals(False)

            self._load_theme_swatches()

            sz = cfg["sizes"]
            self._idle_w.setValue(int(sz.get("idle_width", 164)))
            self._idle_h.setValue(int(sz.get("idle_height", 32)))
            self._compact_w.setValue(int(sz.get("compact_width", 290)))
            self._compact_h.setValue(int(sz.get("compact_height", 42)))
            self._exp_w.setValue(int(sz.get("expanded_width", 440)))
            self._exp_h.setValue(int(sz.get("expanded_height", 230)))
            self._radius_spin.setValue(int(sz.get("corner_radius", 18)))

            an = cfg["animation"]
            self._anim_dur.setValue(int(an.get("duration_ms", 260)))
            self._easing_box.setCurrentText(str(an.get("easing", "OutBack")))
            self._glow_chk.setChecked(bool(an.get("glow_enabled", True)))

            self._populate_modules_list()

            ms = cfg.get("module_settings", {})
            self._mascot_chk.setChecked(bool(ms.get("mascot", {}).get("enabled", True)))
            self._lyrics_net_chk.setChecked(bool(ms.get("lyrics", {}).get("network_enabled", False)))
            w_cfg = ms.get("weather", {})
            self._weather_net_chk.setChecked(bool(w_cfg.get("network_enabled", False)))
            self._weather_city.setText(str(w_cfg.get("city", "Bengaluru")))
            self._weather_lat.setValue(float(w_cfg.get("latitude", 12.9716)))
            self._weather_lon.setValue(float(w_cfg.get("longitude", 77.5946)))

            hk = cfg.get("hotkeys", {})
            for k, edit in self._hotkey_edits.items():
                edit.setText(str(hk.get(k, "")))
        finally:
            self._loading = False
        self._sync_dependent_states()
        self._update_preview()

    def _load_theme_swatches(self) -> None:
        t = self._theme.data
        self._bg_swatch.set_hex_color(str(t.get("background", "#0E1015")))
        self._border_swatch.set_hex_color(str(t.get("border", "#30374A")))
        self._accent_swatch.set_hex_color(str(t.get("accent", "#5B8CFF")))
        self._text_swatch.set_hex_color(str(t.get("text_primary", "#F4F6FB")))
        self._glow_swatch.set_hex_color(str(t.get("glow_color", "#5B8CFF")))

    def _populate_modules_list(self) -> None:
        self._mod_list.clear()
        cfg_mods = self._config.get("modules", default={})
        enabled = set(cfg_mods.get("enabled", []))
        order = list(cfg_mods.get("order", []))
        discovered = self._loader.discovered if self._loader else {}

        all_ids = list(order)
        for mid in sorted(discovered.keys()):
            if mid not in all_ids:
                all_ids.append(mid)

        for mid in all_ids:
            cls = discovered.get(mid)
            label = f"{cls.name} ({mid})" if cls else mid
            per_mod = self._config.get("module_settings", mid, default={})
            is_on = (
                bool(per_mod["enabled"])
                if isinstance(per_mod, dict) and "enabled" in per_mod
                else (mid in enabled)
            )
            item = QListWidgetItem(label)
            if cls and getattr(cls, "description", ""):
                item.setToolTip(cls.description)
            item.setData(Qt.ItemDataRole.UserRole, mid)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if is_on else Qt.CheckState.Unchecked)
            self._mod_list.addItem(item)

    def _on_mascot_chk_toggled(self, checked: bool) -> None:
        if self._loading:
            return
        for i in range(self._mod_list.count()):
            it = self._mod_list.item(i)
            if it.data(Qt.ItemDataRole.UserRole) == "mascot":
                self._mod_list.blockSignals(True)
                it.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
                self._mod_list.blockSignals(False)
                break

    def _on_mod_item_changed(self, item: QListWidgetItem) -> None:
        if self._loading:
            return
        if item.data(Qt.ItemDataRole.UserRole) == "mascot":
            self._mascot_chk.blockSignals(True)
            self._mascot_chk.setChecked(item.checkState() == Qt.CheckState.Checked)
            self._mascot_chk.blockSignals(False)

    def _move_module(self, delta: int) -> None:
        row = self._mod_list.currentRow()
        target = row + delta
        if row < 0 or target < 0 or target >= self._mod_list.count():
            return
        item = self._mod_list.takeItem(row)
        self._mod_list.insertItem(target, item)
        self._mod_list.setCurrentRow(target)

    def _on_theme_selected(self, name: str) -> None:
        if self._loading or not name:
            return
        self._theme.load_theme(name, emit=True)
        self._apply_theme_styles()
        self._load_theme_swatches()
        self._update_preview()

    def _update_preview(self) -> None:
        t = self._theme.data
        self._preview.set_preview(
            self._bg_swatch.hex_color,
            self._border_swatch.hex_color,
            self._accent_swatch.hex_color,
            self._text_swatch.hex_color,
            self._radius_spin.value(),
            self._notch_chk.isChecked(),
            glow=self._glow_swatch.hex_color,
            bg_alt=str(t.get("background_alt", self._bg_swatch.hex_color)),
            text_muted=str(t.get("text_secondary", self._text_swatch.hex_color)),
            glow_enabled=self._glow_chk.isChecked(),
        )

    def _import_theme(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import Theme JSON", "", "JSON Files (*.json)")
        if not path:
            return
        try:
            new_name = self._theme.import_theme(Path(path))
            self._theme_box.blockSignals(True)
            self._theme_box.clear()
            self._theme_box.addItems(self._theme.available_themes())
            self._theme_box.setCurrentText(new_name)
            self._theme_box.blockSignals(False)
            self._on_theme_selected(new_name)
            self._show_status(f"Imported theme '{new_name}'")
        except Exception as exc:
            QMessageBox.warning(self, "Import Failed", str(exc))

    def _export_theme(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Export Theme JSON", f"{self._theme.current_name}.json", "JSON Files (*.json)"
        )
        if not path:
            return
        try:
            self._theme.export_theme(Path(path))
            self._show_status(f"Exported theme to {Path(path).name}")
        except Exception as exc:
            QMessageBox.warning(self, "Export Failed", str(exc))

    def _show_status(self, message: str) -> None:
        self._status_lbl.setText(message)
        self._status_clear_timer.start()

    def _apply_and_save(self) -> None:
        cfg = copy.deepcopy(self._config.data)
        cfg["general"]["monitor"] = int(self._monitor_box.currentData() or 0)
        cfg["general"]["dock_side"] = self._dock_box.currentText()
        cfg["general"]["notch_style"] = self._notch_chk.isChecked()
        cfg["general"]["edge_offset"] = self._edge_offset_spin.value()
        cfg["general"]["theme"] = self._theme_box.currentText() or "default"

        auto_start = self._autostart_chk.isChecked()
        cfg["general"]["auto_start"] = auto_start
        set_auto_start(auto_start, _startup_command())

        cfg["behavior"]["hover_expand"] = self._hover_chk.isChecked()
        cfg["behavior"]["hover_delay_ms"] = self._hover_delay.value()
        cfg["behavior"]["collapse_delay_ms"] = self._collapse_delay.value()
        cfg["behavior"]["scroll_volume"] = self._scroll_vol_chk.isChecked()
        cfg["behavior"]["middle_click_play_pause"] = self._mid_click_chk.isChecked()
        cfg["behavior"]["edge_hide_when_idle"] = self._edge_hide_chk.isChecked()
        cfg["behavior"]["auto_hide_fullscreen"] = self._autohide_chk.isChecked()
        cfg["behavior"]["auto_hide_mode"] = self._autohide_mode.currentText()

        cfg["sizes"]["idle_width"] = self._idle_w.value()
        cfg["sizes"]["idle_height"] = self._idle_h.value()
        cfg["sizes"]["compact_width"] = self._compact_w.value()
        cfg["sizes"]["compact_height"] = self._compact_h.value()
        cfg["sizes"]["expanded_width"] = self._exp_w.value()
        cfg["sizes"]["expanded_height"] = self._exp_h.value()
        cfg["sizes"]["corner_radius"] = self._radius_spin.value()

        cfg["animation"]["duration_ms"] = self._anim_dur.value()
        cfg["animation"]["easing"] = self._easing_box.currentText()
        cfg["animation"]["glow_enabled"] = self._glow_chk.isChecked()

        order: list[str] = []
        enabled: list[str] = []
        for i in range(self._mod_list.count()):
            it = self._mod_list.item(i)
            mid = str(it.data(Qt.ItemDataRole.UserRole))
            order.append(mid)
            is_on = it.checkState() == Qt.CheckState.Checked
            if is_on:
                enabled.append(mid)
            if mid in cfg["module_settings"] and "enabled" in cfg["module_settings"][mid]:
                cfg["module_settings"][mid]["enabled"] = is_on

        cfg["modules"]["order"] = order
        cfg["modules"]["enabled"] = enabled

        cfg["module_settings"]["lyrics"]["network_enabled"] = self._lyrics_net_chk.isChecked()
        cfg["module_settings"]["weather"]["network_enabled"] = self._weather_net_chk.isChecked()
        cfg["module_settings"]["weather"]["city"] = self._weather_city.text().strip() or "Local"
        cfg["module_settings"]["weather"]["latitude"] = self._weather_lat.value()
        cfg["module_settings"]["weather"]["longitude"] = self._weather_lon.value()

        for k, edit in self._hotkey_edits.items():
            cfg["hotkeys"][k] = edit.text().strip()

        # Persist custom color tweaks to active theme JSON
        theme_file = self._theme.themes_dir / f"{cfg['general']['theme']}.json"
        if theme_file.exists():
            t_data = copy.deepcopy(self._theme.data)
            t_data["background"] = self._bg_swatch.hex_color
            t_data["border"] = self._border_swatch.hex_color
            t_data["accent"] = self._accent_swatch.hex_color
            t_data["text_primary"] = self._text_swatch.hex_color
            t_data["glow_color"] = self._glow_swatch.hex_color
            theme_file.write_text(json.dumps(t_data, indent=2) + "\n", encoding="utf-8")
            self._theme.load_theme(cfg["general"]["theme"], emit=True)

        self._config.save(cfg)
        self._bus.emit("config_reloaded", self._config.data)
        self._show_status("Saved & applied")

    def _reset_defaults(self) -> None:
        self._config.save(copy.deepcopy(DEFAULT_CONFIG))
        self._load_from_config()
        self._bus.emit("config_reloaded", self._config.data)
        self._show_status("Restored default settings")
