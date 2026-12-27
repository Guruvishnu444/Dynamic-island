"""Settings UI with live preview, edge-line/spring controls, module ordering, hotkeys, and diagnostics."""

from __future__ import annotations

import copy
import json
from pathlib import Path
import subprocess
import sys
from typing import Any, Optional

from PySide6.QtCore import QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QPainter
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
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QStyle,
    QStyleOptionButton,
    QVBoxLayout,
    QWidget,
)

from edge_island.core.animator import SPRING_PRESETS
from edge_island.core.config import (
    ConfigManager,
    DEFAULT_CONFIG,
    VALID_DOCK_SIDES,
    VALID_EASINGS,
    VALID_SHAPES,
)
from edge_island.core.event_bus import EventBus
from edge_island.core.hotkeys import HotkeyManager
from edge_island.core.logger import get_logger
from edge_island.core.module_loader import ModuleLoader
from edge_island.core.persistence import atomic_write_text
from edge_island.core.theme import THEME_COLORS, ThemeManager, contrast_text_for
from edge_island import __version__
from edge_island.core.updates import installed
from edge_island.core.winutil import get_app_dir, get_auto_start, get_data_dir, set_auto_start
from edge_island.ui.widgets.color_button import ColorSwatchButton, PillPreviewWidget
from edge_island.ui.widgets.icons import make_icon
from edge_island.ui.widgets.scroll import configure_list_scrolling

log = get_logger("ui.settings_window")


def _startup_command() -> str:
    if getattr(sys, "frozen", False):
        return subprocess.list2cmdline([sys.executable])
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    launcher = pythonw if pythonw.exists() else Path(sys.executable)
    main_py = get_app_dir() / "main.py"
    return subprocess.list2cmdline([str(launcher), str(main_py)])


class PreferenceSwitch(QCheckBox):
    """Keep native checkbox semantics and give the thumb a distinct on/off position."""

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        rect = QRectF(self.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, opt, self))
        right = self.isChecked() != self.isRightToLeft()
        size = rect.height() - 6
        x = rect.right() - size - 3 if right else rect.left() + 3
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self.property("thumbOn") if self.isChecked() else self.property("thumbOff")))
        if not self.isEnabled():
            painter.setOpacity(0.6)
        painter.drawEllipse(QRectF(x, rect.top() + 3, size, size))


class SettingsWindow(QWidget):
    """Comprehensive live-preview settings window writing directly to config.json & themes."""

    def __init__(
        self,
        config: ConfigManager,
        theme: ThemeManager,
        event_bus: EventBus,
        loader: Optional[ModuleLoader] = None,
        hotkeys: Optional[HotkeyManager] = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._theme = theme
        self._bus = event_bus
        self._loader = loader
        self._hotkeys = hotkeys
        self._loading = False

        self.setObjectName("SettingsRoot")
        self.setWindowTitle("Edge Island Settings")
        self.resize(820, 630)
        self.setMinimumSize(680, 440)

        self._status_clear_timer = QTimer(self)
        self._status_clear_timer.setSingleShot(True)
        self._status_clear_timer.setInterval(2600)
        self._status_clear_timer.timeout.connect(lambda: self._status_lbl.setText(""))

        shell = QHBoxLayout(self)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)
        rail = QFrame(self)
        rail.setObjectName("SettingsRail")
        rail.setFixedWidth(180)
        nav = QVBoxLayout(rail)
        nav.setContentsMargins(12, 24, 12, 18)
        nav.setSpacing(8)
        brand = QHBoxLayout()
        brand.setContentsMargins(9, 0, 0, 16)
        self._brand = QLabel()
        brand.addWidget(self._brand)
        name = QLabel("Edge Island")
        name.setObjectName("BrandName")
        brand.addWidget(name, 1)
        nav.addLayout(brand)
        self._sections = QListWidget(rail)
        self._sections.setObjectName("Sections")
        self._sections.setAccessibleName("Settings sections")
        self._sections.setIconSize(QSize(19, 19))
        self._sections.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._sections.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        nav.addWidget(self._sections, 1)
        self._theme_badge = QLabel()
        self._theme_badge.setObjectName("SectionDesc")
        self._theme_badge.setIndent(10)
        nav.addWidget(self._theme_badge)
        shell.addWidget(rail)

        root = QVBoxLayout()
        root.setContentsMargins(22, 21, 18, 14)
        root.setSpacing(12)
        shell.addLayout(root, 1)
        self._heading = QLabel()
        self._heading.setObjectName("SettingsTitle")
        root.addWidget(self._heading)
        self._tabs = QStackedWidget()
        self._settings_tab_indexes: dict[str, int] = {}
        self._tab_art: list[str] = []
        tab_specs = (
            ("General & Shell", "Shell", "monitor", self._build_general_tab),
            ("Appearance & Motion", "Appearance", "palette", self._build_appearance_tab),
            ("Scroll/Pages", "Navigation", "pages", self._build_scroll_pages_tab),
            ("Media & Stats", "Media", "music", self._build_media_stats_tab),
            ("Modules & Features", "Modules", "grid", self._build_modules_tab),
            ("Hotkeys & Status", "Shortcuts", "keyboard", self._build_hotkeys_tab),
        )
        for full_title, short_title, icon_name, builder in tab_specs:
            self._tab_art.append(icon_name)
            index = self._tabs.addWidget(self._wrap_scroll(builder()))
            item = QListWidgetItem(short_title, self._sections)
            item.setToolTip(full_title)
            item.setData(Qt.ItemDataRole.UserRole, short_title)
            self._settings_tab_indexes[full_title] = index
        self._sections.currentRowChanged.connect(self._tabs.setCurrentIndex)
        self._tabs.currentChanged.connect(self._sync_section)
        root.addWidget(self._tabs, 1)

        # Footer action bar
        footer_bar = QFrame(self)
        footer_bar.setObjectName("FooterBar")
        footer = QHBoxLayout(footer_bar)
        footer.setContentsMargins(0, 10, 6, 2)
        footer.setSpacing(10)

        reset_btn = QPushButton("Reset Defaults", footer_bar)
        reset_btn.setProperty("subtle", True)
        reset_btn.setToolTip("Restore factory default settings in config.json")
        reset_btn.clicked.connect(self._reset_defaults)

        self._status_lbl = QLabel("", footer_bar)
        self._status_lbl.setObjectName("SectionDesc")

        apply_btn = QPushButton("Save && Apply", footer_bar)
        apply_btn.setProperty("primary", True)
        apply_btn.setDefault(True)
        apply_btn.setToolTip("Write changes to config.json and apply immediately")
        apply_btn.clicked.connect(self._apply_and_save)

        close_btn = QPushButton("Close", footer_bar)
        close_btn.setToolTip("Close settings window")
        close_btn.clicked.connect(self.hide)

        footer.addWidget(reset_btn)
        footer.addWidget(self._status_lbl, 1)
        footer.addWidget(apply_btn)
        footer.addWidget(close_btn)
        root.addWidget(footer_bar)

        self._bus.subscribe("theme_reloaded", self._on_theme_reloaded)
        self._bus.subscribe("hotkey_statuses_updated", self._on_hotkey_statuses_updated)
        self._bus.subscribe("media_updated", self._refresh_diagnostics)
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
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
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
        place_box = QGroupBox("Position", w)
        place_form = self._configured_form(place_box)

        self._monitor_box = QComboBox()
        self._monitor_box.setToolTip("Select Primary monitor, Follow Mouse across monitors, or a specific display")
        self._monitor_box.addItem("Primary Monitor", "primary")
        self._monitor_box.addItem("Follow Mouse", "follow_mouse")
        for idx, scr in enumerate(QApplication.screens()):
            g = scr.geometry()
            self._monitor_box.addItem(f"Monitor {idx}: {scr.name()} ({g.width()}×{g.height()})", idx)

        self._dock_box = QComboBox()
        self._dock_box.addItems(list(VALID_DOCK_SIDES))
        self._dock_box.setToolTip("Screen edge where the edge line rests and the island pops out")

        place_form.addRow("Monitor:", self._monitor_box)
        place_form.addRow("Dock Side:", self._dock_box)
        layout.addWidget(place_box)

        # Interaction & Scroll group
        beh_box = QGroupBox("Interaction", w)
        beh_form = self._configured_form(beh_box)

        self._hover_chk = PreferenceSwitch("Expand on hover")
        self._hover_chk.toggled.connect(self._sync_dependent_states)
        self._mid_click_chk = PreferenceSwitch("Middle-click toggles play/pause")
        self._scroll_invert_chk = PreferenceSwitch("Reverse scrolling and swiping")
        self._scroll_wrap_chk = PreferenceSwitch("Loop through tabs")
        self._remember_page_chk = PreferenceSwitch("Remember the last tab")
        self._mascot_chk = PreferenceSwitch("Show the island mascot")
        self._mascot_chk.toggled.connect(self._on_mascot_chk_toggled)

        beh_form.addRow("", self._hover_chk)
        beh_form.addRow("", self._mid_click_chk)
        beh_form.addRow("", self._scroll_invert_chk)
        beh_form.addRow("", self._scroll_wrap_chk)
        beh_form.addRow("", self._remember_page_chk)
        beh_form.addRow("", self._mascot_chk)
        layout.addWidget(beh_box)

        # Indicators group
        ind_box = QGroupBox("Live Indicators", w)
        ind_form = self._configured_form(ind_box)

        self._privacy_chk = PreferenceSwitch("Show camera and microphone indicators")
        self._dnd_chk = PreferenceSwitch("Show Do Not Disturb state (Windows 11)")
        self._dnd_chk.setToolTip(
            "Uses the Windows notification mode API. The indicator stays unavailable "
            "when Windows or the app context does not expose that API."
        )
        self._lock_keys_chk = PreferenceSwitch("Show Caps Lock and Num Lock changes")

        ind_form.addRow("", self._privacy_chk)
        ind_form.addRow("", self._dnd_chk)
        ind_form.addRow("", self._lock_keys_chk)
        layout.addWidget(ind_box)

        # Fullscreen & startup group
        sys_box = QGroupBox("Fullscreen && Startup", w)
        sys_form = self._configured_form(sys_box)

        self._autohide_chk = PreferenceSwitch("Hide Edge Island in full screen")
        self._autohide_chk.toggled.connect(self._sync_dependent_states)

        self._autohide_mode = QComboBox()
        self._autohide_mode.addItems(["hide", "minimal"])
        self._autohide_mode.setToolTip(
            "Hide removes the edge blade during fullscreen. Minimal keeps only the blade visible and noninteractive."
        )

        self._autostart_chk = PreferenceSwitch("Start Edge Island when I sign in")
        self._updates_chk = PreferenceSwitch("Download updates and install at next launch")
        self._updates_chk.setToolTip("Checks GitHub daily and verifies each download before installation.")

        sys_form.addRow("", self._autohide_chk)
        sys_form.addRow("Auto-Hide Mode:", self._autohide_mode)
        sys_form.addRow("", self._autostart_chk)
        if installed():
            sys_form.addRow("", self._updates_chk)
        sys_form.addRow("Version", QLabel(f"Edge Island {__version__}"))
        layout.addWidget(sys_box)

        layout.addStretch(1)
        return w

    def _build_appearance_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(2, 4, 6, 8)
        layout.setSpacing(12)

        self._preview = PillPreviewWidget(self._theme.data, w)
        layout.addWidget(self._preview)

        # Theme & Colors group
        theme_box = QGroupBox("Theme && Palette", w)
        theme_form = self._configured_form(theme_box)

        theme_row = QHBoxLayout()
        theme_row.setSpacing(8)
        self._theme_box = QComboBox()
        self._theme_box.currentIndexChanged.connect(self._on_theme_index_changed)
        imp_btn = QPushButton("Import...")
        imp_btn.clicked.connect(self._import_theme)
        exp_btn = QPushButton("Export...")
        exp_btn.clicked.connect(self._export_theme)
        theme_row.addWidget(self._theme_box, 1)
        theme_row.addWidget(imp_btn)
        theme_row.addWidget(exp_btn)
        theme_form.addRow("Active Theme:", theme_row)
        self._prism_hint = QLabel("Prism gives each page its own colors. Accent changes the Music controls.")
        self._prism_hint.setWordWrap(True)
        self._prism_hint.setProperty("muted", True)
        theme_form.addRow(self._prism_hint)

        theme_tokens = self._theme.data
        swatch_border = str(theme_tokens["border"])
        swatch_focus = THEME_COLORS["text_primary"]
        self._bg_swatch = ColorSwatchButton(
            str(theme_tokens["background"]), swatch_border, swatch_focus,
            tooltip="Primary island surface color",
        )
        self._border_swatch = ColorSwatchButton(
            str(theme_tokens["border"]), swatch_border, swatch_focus,
            tooltip="Card border color and opacity",
            allow_alpha=True,
        )
        self._accent_swatch = ColorSwatchButton(
            str(theme_tokens["accent"]), swatch_border, swatch_focus,
            tooltip="Accent color",
        )
        self._alert_swatch = ColorSwatchButton(
            str(theme_tokens["danger"]), swatch_border, swatch_focus,
            tooltip="Alerts and delete controls",
        )
        self._text_swatch = ColorSwatchButton(
            str(theme_tokens["text_primary"]), swatch_border, swatch_focus,
            tooltip="Primary foreground text color",
        )
        self._palette_swatches = (
            self._bg_swatch, self._border_swatch, self._accent_swatch, self._text_swatch, self._alert_swatch,
        )
        for sw in self._palette_swatches:
            sw.color_changed.connect(lambda _c: self._update_preview())

        palette_grid = QWidget()
        pgrid = QGridLayout(palette_grid)
        pgrid.setContentsMargins(0, 2, 0, 2)
        pgrid.setHorizontalSpacing(10)
        pgrid.setVerticalSpacing(8)
        pgrid.addWidget(QLabel("Background"), 0, 0)
        pgrid.addWidget(self._bg_swatch, 0, 1)
        pgrid.addWidget(QLabel("Card Border"), 0, 2)
        pgrid.addWidget(self._border_swatch, 0, 3)
        pgrid.addWidget(QLabel("Accent"), 1, 0)
        pgrid.addWidget(self._accent_swatch, 1, 1)
        pgrid.addWidget(QLabel("Text"), 1, 2)
        pgrid.addWidget(self._text_swatch, 1, 3)
        pgrid.addWidget(QLabel("Alerts"), 2, 0)
        pgrid.addWidget(self._alert_swatch, 2, 1)
        pgrid.setColumnStretch(4, 1)
        theme_form.addRow("Colors:", palette_grid)
        layout.addWidget(theme_box)

        # Edge Line group
        el_box = QGroupBox("Edge line", w)
        el_form = self._configured_form(el_box)

        self._el_len = self._spin(40, 360)
        self._el_thick = self._spin(2, 12)
        self._el_offset = self._spin(-500, 500)
        self._el_color = QLineEdit()
        self._el_color.setPlaceholderText("Black (default), white, auto, or #RRGGBB")
        self._el_hide_idle = PreferenceSwitch("Keep the hover area active when the line is hidden")
        self._el_reveal_delay = self._spin(0, 500, " ms")
        self._el_collapse_delay = self._spin(0, 3000, " ms")

        el_form.addRow("Line Size (L × T):", self._pair(self._el_len, self._el_thick))
        el_form.addRow("Line Offset:", self._el_offset)
        el_form.addRow("Line Color:", self._el_color)
        el_form.addRow("Reveal / Collapse:", self._pair(self._el_reveal_delay, self._el_collapse_delay))
        el_form.addRow("", self._el_hide_idle)
        layout.addWidget(el_box)

        # Sizes, Scale & Shape group
        size_box = QGroupBox("Shape, Scale && Dimensions", w)
        size_form = self._configured_form(size_box)

        self._shape_box = QComboBox()
        self._shape_box.addItems(list(VALID_SHAPES))
        self._shape_box.currentTextChanged.connect(lambda _t: self._update_preview())

        self._scale_spin = QDoubleSpinBox()
        self._scale_spin.setRange(0.8, 1.3)
        self._scale_spin.setSingleStep(0.05)
        self._scale_spin.setDecimals(2)

        self._off_x_spin = self._spin(-500, 500)
        self._off_y_spin = self._spin(-500, 500)

        self._idle_w = self._spin(60, 600)
        self._idle_h = self._spin(20, 120)
        self._compact_w = self._spin(140, 800)
        self._compact_h = self._spin(28, 160)
        self._exp_w = self._spin(240, 1000)
        self._exp_h = self._spin(120, 700)
        self._radius_spin = self._spin(4, 48)
        self._radius_spin.valueChanged.connect(self._update_preview)

        size_form.addRow("Shape:", self._shape_box)
        size_form.addRow("Scale (0.80–1.30):", self._scale_spin)
        size_form.addRow("Position Offset (X, Y):", self._pair(self._off_x_spin, self._off_y_spin))
        size_form.addRow("Compact Size (W × H):", self._pair(self._compact_w, self._compact_h))
        size_form.addRow("Expanded Size (W × H):", self._pair(self._exp_w, self._exp_h))
        size_form.addRow("Corner Radius:", self._radius_spin)
        layout.addWidget(size_box)

        # Spring Motion group
        anim_box = QGroupBox("Spring Motion", w)
        anim_form = self._configured_form(anim_box)

        self._preset_box = QComboBox()
        self._preset_box.addItems(list(VALID_EASINGS))
        self._preset_box.currentTextChanged.connect(self._on_preset_changed)

        self._speed_spin = QDoubleSpinBox()
        self._speed_spin.setRange(0.5, 2.0)
        self._speed_spin.setSingleStep(0.1)
        self._speed_spin.setDecimals(2)

        self._stiff_spin = self._spin(60, 900, "")
        self._damp_spin = self._spin(6, 80, "")

        anim_form.addRow("Spring Preset:", self._preset_box)
        anim_form.addRow("Speed Multiplier:", self._speed_spin)
        anim_form.addRow("Stiffness / Damping:", self._pair(self._stiff_spin, self._damp_spin))
        layout.addWidget(anim_box)

        layout.addStretch(1)
        return w

    def _build_scroll_pages_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(2, 4, 6, 8)
        layout.setSpacing(12)

        page_box = QGroupBox("Page Transitions", w)
        page_form = self._configured_form(page_box)
        self._page_transition_box = QComboBox()
        for label, value in (
            ("Short slide", "shared_axis_y"),
            ("Slide and fade", "slide_fade"),
            ("Slide", "slide"),
            ("Fade", "fade"),
            ("None", "none"),
        ):
            self._page_transition_box.addItem(label, value)
        self._scroll_smoothing_spin = QDoubleSpinBox()
        self._scroll_smoothing_spin.setRange(0.0, 1.0)
        self._scroll_smoothing_spin.setSingleStep(0.05)
        self._scroll_smoothing_spin.setDecimals(2)
        self._snap_strength_spin = QDoubleSpinBox()
        self._snap_strength_spin.setRange(0.0, 1.0)
        self._snap_strength_spin.setSingleStep(0.05)
        self._snap_strength_spin.setDecimals(2)
        self._reduce_motion_box = QComboBox()
        self._reduce_motion_box.addItems(["auto", "on", "off"])
        page_form.addRow("Transition:", self._page_transition_box)
        page_form.addRow("Scroll smoothing:", self._scroll_smoothing_spin)
        page_form.addRow("Snap strength:", self._snap_strength_spin)
        page_form.addRow("Reduce motion:", self._reduce_motion_box)
        layout.addWidget(page_box)

        shortcuts = QLabel("Use Ctrl+Tab or Ctrl+Shift+Tab to move between pages. "
                           "Use Ctrl+1 to Ctrl+9 to jump to a page and Esc to collapse.")
        shortcuts.setWordWrap(True)
        shortcuts.setProperty("muted", True)
        layout.addWidget(shortcuts)

        debug_box = QGroupBox("Diagnostics", w)
        debug_form = self._configured_form(debug_box)
        self._page_input_debug_chk = PreferenceSwitch("Log wheel/touchpad event deltas")
        self._frame_stats_chk = PreferenceSwitch("Log p50, p95, and max transition frame time")
        debug_form.addRow("", self._page_input_debug_chk)
        debug_form.addRow("", self._frame_stats_chk)
        layout.addWidget(debug_box)
        layout.addStretch(1)
        return w

    def _build_media_stats_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(2, 4, 6, 8)
        layout.setSpacing(12)

        media_box = QGroupBox("Now Playing", w)
        media_form = self._configured_form(media_box)
        self._media_animations_chk = PreferenceSwitch("Animate playback controls")
        self._media_equalizer_chk = PreferenceSwitch("Show equalizer bars")
        self._media_art_style_box = QComboBox()
        self._media_art_style_box.addItem("Square", "square")
        self._media_art_style_box.addItem("Vinyl", "vinyl")
        media_form.addRow("Animations:", self._media_animations_chk)
        media_form.addRow("Equalizer:", self._media_equalizer_chk)
        media_form.addRow("Artwork style:", self._media_art_style_box)
        online_note = QLabel(
            "Online artwork is unavailable until a cover-art provider approves this use.", w
        )
        online_note.setObjectName("SectionDesc")
        online_note.setWordWrap(True)
        online_note.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        media_form.addRow("Online artwork:", online_note)
        layout.addWidget(media_box)

        stats_box = QGroupBox("System Info", w)
        stats_form = self._configured_form(stats_box)
        self._stats_sparklines_chk = PreferenceSwitch("Show 60-second CPU, RAM, and Disk sparklines")
        stats_form.addRow("Sparklines:", self._stats_sparklines_chk)
        layout.addWidget(stats_box)

        layout.addStretch(1)
        return w

    def _build_modules_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(2, 4, 6, 8)
        layout.setSpacing(12)

        mod_box = QGroupBox("Enabled Modules && Page Order", w)
        mod_lay = QVBoxLayout(mod_box)
        mod_lay.setSpacing(8)

        hint = QLabel("Check modules to enable them and arrange the order of expanded pages.")
        hint.setObjectName("SectionDesc")
        hint.setWordWrap(True)
        mod_lay.addWidget(hint)

        self._mod_list = QListWidget()
        configure_list_scrolling(self._mod_list)
        self._mod_list.setObjectName("ModulesList")
        self._mod_list.setMinimumHeight(180)
        self._mod_list.itemChanged.connect(self._on_mod_item_changed)
        mod_lay.addWidget(self._mod_list)

        order_row = QHBoxLayout()
        order_row.setSpacing(8)
        up_b = QPushButton("Move Up")
        dn_b = QPushButton("Move Down")
        up_b.clicked.connect(lambda: self._move_module(-1))
        dn_b.clicked.connect(lambda: self._move_module(1))
        order_row.addWidget(up_b)
        order_row.addWidget(dn_b)
        order_row.addStretch(1)
        mod_lay.addLayout(order_row)
        layout.addWidget(mod_box)

        # Notes & Clipboard settings
        notes_box = QGroupBox("Sticky Notes && Clipboard", w)
        nf = self._configured_form(notes_box)

        self._notes_palette_box = QComboBox()
        self._notes_palette_box.addItems(["monochrome", "classic"])
        self._cb_persist_chk = PreferenceSwitch("Persist clipboard history to %LOCALAPPDATA% (off = RAM only)")
        self._cb_persist_chk.setToolTip(
            "Copied text and images are saved as local files without encryption. "
            "Turn this off before copying sensitive information; existing files are kept."
        )

        nf.addRow("Notes Palette:", self._notes_palette_box)
        nf.addRow("", self._cb_persist_chk)
        layout.addWidget(notes_box)

        # Opt-In Online Services
        opt_box = QGroupBox("Lyrics && Weather Services", w)
        opt_form = self._configured_form(opt_box)

        self._lyrics_net_chk = PreferenceSwitch("Allow Lyrics module online lookup (lrclib.net)")
        self._lyrics_offset_spin = self._spin(-2000, 2000, " ms")
        self._lyrics_offset_spin.setSingleStep(50)

        self._weather_net_chk = PreferenceSwitch("Allow Weather module online lookup (open-meteo.com)")
        self._weather_net_chk.toggled.connect(self._sync_dependent_states)
        self._weather_city = QLineEdit()
        self._weather_lat = QDoubleSpinBox()
        self._weather_lat.setRange(-90.0, 90.0)
        self._weather_lat.setDecimals(4)
        self._weather_lon = QDoubleSpinBox()
        self._weather_lon.setRange(-180.0, 180.0)
        self._weather_lon.setDecimals(4)

        opt_form.addRow("", self._lyrics_net_chk)
        opt_form.addRow("Lyrics Sync Offset:", self._lyrics_offset_spin)
        opt_form.addRow("", self._weather_net_chk)
        opt_form.addRow("Weather City:", self._weather_city)
        opt_form.addRow("Coords (Lat, Lon):", self._pair(self._weather_lat, self._weather_lon))
        layout.addWidget(opt_box)

        layout.addStretch(1)
        return w

    def _build_hotkeys_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(2, 4, 6, 8)
        layout.setSpacing(12)

        hk_box = QGroupBox("Keyboard shortcuts", w)
        form = self._configured_form(hk_box)
        self._hotkey_edits: dict[str, QLineEdit] = {}
        self._hotkey_status_lbls: dict[str, QLabel] = {}
        labels = {
            "toggle_island": ("Toggle Island:", "Show, reveal, or hide the island"),
            "hide_show": ("Hide / Show (0% CPU):", "Park all timers & hide completely until pressed again"),
            "play_pause": ("Play / Pause:", "Toggle playback on active media session"),
            "next_track": ("Next Track:", "Skip to next track"),
            "prev_track": ("Previous Track:", "Return to previous track"),
            "quick_note": ("Quick Note:", "Pop out Edge Island directly to a new Sticky Note"),
        }
        for key, (lbl, tip) in labels.items():
            row = QWidget()
            rlay = QHBoxLayout(row)
            rlay.setContentsMargins(0, 0, 0, 0)
            rlay.setSpacing(8)
            edit = QLineEdit()
            edit.setPlaceholderText("e.g. Ctrl+Alt+P")
            edit.setToolTip(tip)
            edit.textChanged.connect(self._check_hotkey_duplicates)
            st = QLabel("")
            st.setObjectName("SectionDesc")
            st.setMinimumWidth(145)
            rlay.addWidget(edit, 1)
            rlay.addWidget(st)
            self._hotkey_edits[key] = edit
            self._hotkey_status_lbls[key] = st
            form.addRow(lbl, row)

        hint = QLabel("Use combinations like Ctrl+Alt+I, Ctrl+Shift+Space. Leave blank to disable.")
        hint.setObjectName("SectionDesc")
        hint.setWordWrap(True)
        form.addRow("", hint)
        layout.addWidget(hk_box)

        # About & Backend Status
        about_box = QGroupBox("Diagnostics and storage", w)
        ab_form = self._configured_form(about_box)
        self._media_backend_lbl = QLabel("Unknown")
        self._media_backend_lbl.setWordWrap(True)
        self._media_art_lbl = QLabel("artwork=placeholder; thumbnail=none")
        self._media_art_lbl.setWordWrap(True)
        self._copy_diagnostics_btn = QPushButton("Copy Diagnostics")
        self._copy_diagnostics_btn.clicked.connect(self._copy_diagnostics)
        self._notif_backend_lbl = QLabel("Disabled")
        self._notif_backend_lbl.setWordWrap(True)
        self._vis_backend_lbl = QLabel("Disabled")
        self._vis_backend_lbl.setWordWrap(True)
        self._data_dir_lbl = QLabel(str(get_data_dir()))
        self._data_dir_lbl.setObjectName("SectionDesc")
        self._data_dir_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        ab_form.addRow("Media SMTC:", self._media_backend_lbl)
        ab_form.addRow("Current Artwork:", self._media_art_lbl)
        ab_form.addRow("", self._copy_diagnostics_btn)
        ab_form.addRow("Notifications:", self._notif_backend_lbl)
        ab_form.addRow("Visualizer:", self._vis_backend_lbl)
        ab_form.addRow("Data Folder:", self._data_dir_lbl)
        layout.addWidget(about_box)

        layout.addStretch(1)
        return w

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._refresh_diagnostics()

    def _refresh_diagnostics(self, *_args: Any) -> None:
        if self._loader:
            inst = self._loader.instances
            m = inst.get("media")
            self._media_backend_lbl.setText(m.status_reason() if m and hasattr(m, "status_reason") else "Inactive")
            self._media_art_lbl.setText(
                m.diagnostics_summary() if m and hasattr(m, "diagnostics_summary") else "artwork=placeholder; thumbnail=none"
            )
            n = inst.get("notifications")
            self._notif_backend_lbl.setText(
                n.status_reason() if n and hasattr(n, "status_reason") else "Disabled (opt-in off)"
            )
            v = inst.get("visualizer")
            self._vis_backend_lbl.setText(
                v.status_reason() if v and hasattr(v, "status_reason") else "Disabled (opt-in off)"
            )
        if self._hotkeys:
            self._on_hotkey_statuses_updated("hotkey_statuses_updated", self._hotkeys.statuses)

    def _copy_diagnostics(self) -> None:
        media = self._loader.instances.get("media") if self._loader else None
        artwork = media.diagnostics_summary() if media and hasattr(media, "diagnostics_summary") else "artwork=placeholder; thumbnail=none"
        QApplication.clipboard().setText(f"Edge Island diagnostics\n{artwork}")
        self._show_status("Diagnostics copied")

    def _on_hotkey_statuses_updated(self, _event: str, statuses: Any) -> None:
        if not isinstance(statuses, dict):
            return
        for k, st_lbl in self._hotkey_status_lbls.items():
            info = statuses.get(k)
            if isinstance(info, dict):
                st_lbl.setText(str(info.get("message", "")))

    def _check_hotkey_duplicates(self) -> None:
        counts: dict[str, int] = {}
        norms: dict[str, str] = {}
        for k, ed in self._hotkey_edits.items():
            raw = ed.text().strip()
            if not raw:
                norms[k] = ""
                continue
            norm = "+".join(p.strip().lower() for p in raw.split("+") if p.strip())
            norms[k] = norm
            counts[norm] = counts.get(norm, 0) + 1
        for k, st_lbl in self._hotkey_status_lbls.items():
            norm = norms.get(k, "")
            if norm and counts.get(norm, 0) > 1:
                st_lbl.setText("Conflict: duplicate shortcut")

    def _on_preset_changed(self, preset: str) -> None:
        if self._loading or preset not in SPRING_PRESETS:
            return
        k, c = SPRING_PRESETS[preset]
        self._stiff_spin.setValue(int(k))
        self._damp_spin.setValue(int(c))

    @staticmethod
    def _spin(mn: int, mx: int, suffix: str = " px") -> QSpinBox:
        s = QSpinBox()
        s.setRange(mn, mx)
        if suffix:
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
        self._autohide_mode.setEnabled(self._autohide_chk.isChecked())
        weather_on = self._weather_net_chk.isChecked()
        self._weather_city.setEnabled(weather_on)
        self._weather_lat.setEnabled(weather_on)
        self._weather_lon.setEnabled(weather_on)

    def _sync_section(self, index: int) -> None:
        if index < 0:
            return
        self._sections.setCurrentRow(index)
        self._heading.setText(self._sections.item(index).data(Qt.ItemDataRole.UserRole))
        for row, icon in enumerate(self._tab_art):
            key = "accent" if index == row else "text_secondary"
            self._sections.item(row).setIcon(make_icon(icon, self._theme.color(key), 19))

    def _apply_theme_styles(self) -> None:
        self.setStyleSheet(self._theme.build_settings_stylesheet())
        t = self._theme.data
        for switch in self.findChildren(PreferenceSwitch):
            switch.setProperty("thumbOn", contrast_text_for(t["accent"]))
            switch.setProperty("thumbOff", t["text_primary"])
        self._prism_hint.setVisible(self._theme.current_name == "prism")
        self._brand.setPixmap(make_icon("island", t["accent"], 25).pixmap(QSize(25, 25)))
        self._sync_section(self._tabs.currentIndex())
        self._theme_badge.setText(f"{t.get('name', self._theme.current_name)}   ·   v{__version__}")
        border_hex = str(t["border"])
        for sw in self._palette_swatches:
            sw.set_chrome_colors(border_hex, THEME_COLORS["text_primary"])

    def _on_theme_reloaded(self, _event: str, _data: Any) -> None:
        self._apply_theme_styles()
        self._load_theme_swatches()
        self._update_preview()

    def _populate_theme_picker(self, selected_id: str) -> None:
        self._theme_box.blockSignals(True)
        self._theme_box.clear()
        for theme_id in self._theme.available_themes():
            self._theme_box.addItem(self._theme.theme_label(theme_id), theme_id)
        index = self._theme_box.findData(selected_id)
        self._theme_box.setCurrentIndex(index if index >= 0 else self._theme_box.findData("default"))
        self._theme_box.blockSignals(False)

    def _on_theme_index_changed(self, index: int) -> None:
        if self._loading or index < 0:
            return
        theme_id = self._theme_box.itemData(index)
        if theme_id:
            self._on_theme_selected(str(theme_id))

    def _load_from_config(self) -> None:
        self._loading = True
        try:
            cfg = self._config.data
            gen = cfg["general"]
            mon_val = gen.get("monitor", "primary")
            mon_match = self._monitor_box.findData(mon_val)
            self._monitor_box.setCurrentIndex(mon_match if mon_match >= 0 else 0)
            self._dock_box.setCurrentText(str(gen.get("dock_side", "top")))
            self._autostart_chk.setChecked(get_auto_start())
            self._updates_chk.setChecked(bool(gen.get("automatic_updates", True)))

            beh = cfg["behavior"]
            self._hover_chk.setChecked(bool(beh.get("hover_expand", True)))
            self._mid_click_chk.setChecked(bool(beh.get("middle_click_play_pause", True)))
            self._scroll_invert_chk.setChecked(bool(beh.get("scroll_invert", False)))
            self._scroll_wrap_chk.setChecked(bool(beh.get("scroll_wrap", True)))
            self._remember_page_chk.setChecked(bool(beh.get("remember_last_page", True)))
            self._autohide_chk.setChecked(bool(beh.get("auto_hide_fullscreen", True)))
            self._autohide_mode.setCurrentText(str(beh.get("auto_hide_mode", "hide")))

            ind = cfg.get("indicators", {})
            self._privacy_chk.setChecked(bool(ind.get("privacy_dots", True)))
            self._dnd_chk.setChecked(bool(ind.get("dnd_pill", True)))
            self._lock_keys_chk.setChecked(bool(ind.get("lock_keys_pill", False)))

            self._populate_theme_picker(str(gen.get("theme", "default")))
            self._load_theme_swatches()

            el = cfg.get("edge_line", {})
            self._el_len.setValue(int(el.get("length", 120)))
            self._el_thick.setValue(int(el.get("thickness", 4)))
            self._el_offset.setValue(int(el.get("offset", 0)))
            self._el_color.setText(str(el.get("color", DEFAULT_CONFIG["edge_line"]["color"])))
            self._el_hide_idle.setChecked(bool(el.get("hide_when_idle", False)))
            self._el_reveal_delay.setValue(int(el.get("reveal_delay_ms", 60)))
            self._el_collapse_delay.setValue(
                int(el.get("collapse_delay_ms", DEFAULT_CONFIG["edge_line"]["collapse_delay_ms"]))
            )

            app_cfg = cfg.get("appearance", {})
            self._shape_box.setCurrentText(str(app_cfg.get("shape", "pill")))
            self._scale_spin.setValue(float(app_cfg.get("scale", 1.0)))
            self._off_x_spin.setValue(int(app_cfg.get("offset_x", 0)))
            self._off_y_spin.setValue(int(app_cfg.get("offset_y", 0)))

            sz = cfg["sizes"]
            self._idle_w.setValue(int(sz.get("idle_width", 164)))
            self._idle_h.setValue(int(sz.get("idle_height", 32)))
            self._compact_w.setValue(int(sz.get("compact_width", 290)))
            self._compact_h.setValue(int(sz.get("compact_height", 42)))
            self._exp_w.setValue(int(sz.get("expanded_width", DEFAULT_CONFIG["sizes"]["expanded_width"])))
            self._exp_h.setValue(int(sz.get("expanded_height", DEFAULT_CONFIG["sizes"]["expanded_height"])))
            self._radius_spin.setValue(int(sz.get("corner_radius", DEFAULT_CONFIG["sizes"]["corner_radius"])))

            an = cfg["animation"]
            self._preset_box.setCurrentText(str(an.get("preset", "Snappy")))
            self._speed_spin.setValue(float(an.get("speed", 1.0)))
            self._stiff_spin.setValue(int(round(float(an.get("stiffness", 340)))))
            self._damp_spin.setValue(int(round(float(an.get("damping", 28)))))

            scroll_idx = self._page_transition_box.findData(an.get("page_transition", "shared_axis_y"))
            self._page_transition_box.setCurrentIndex(scroll_idx if scroll_idx >= 0 else 0)
            self._scroll_smoothing_spin.setValue(float(beh.get("scroll_smoothing", 0.35)))
            self._snap_strength_spin.setValue(float(beh.get("snap_strength", 0.5)))
            self._reduce_motion_box.setCurrentText(str(an.get("reduce_motion", "auto")))
            debug = cfg.get("debug", {})
            self._page_input_debug_chk.setChecked(bool(debug.get("page_input", False)))
            self._frame_stats_chk.setChecked(bool(debug.get("frame_stats", False)))

            self._populate_modules_list()

            ms = cfg.get("module_settings", {})
            media_cfg = ms.get("media", {})
            self._media_animations_chk.setChecked(bool(media_cfg.get("animations", True)))
            self._media_equalizer_chk.setChecked(bool(media_cfg.get("equalizer", True)))
            art_style_idx = self._media_art_style_box.findData(media_cfg.get("art_style", "square"))
            self._media_art_style_box.setCurrentIndex(art_style_idx if art_style_idx >= 0 else 0)
            self._stats_sparklines_chk.setChecked(
                bool(ms.get("system_stats", {}).get("sparklines", False))
            )
            self._mascot_chk.setChecked(bool(ms.get("mascot", {}).get("enabled", False)))
            self._notes_palette_box.setCurrentText(str(ms.get("sticky_notes", {}).get("palette", "monochrome")))
            self._cb_persist_chk.setChecked(bool(ms.get("clipboard", {}).get("persist_history", False)))
            self._lyrics_net_chk.setChecked(bool(ms.get("lyrics", {}).get("network_enabled", False)))
            self._lyrics_offset_spin.setValue(int(ms.get("lyrics", {}).get("sync_offset_ms", 0)))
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
        self._refresh_diagnostics()

    def _load_theme_swatches(self) -> None:
        t = self._theme.data
        self._bg_swatch.set_hex_color(str(t["background"]))
        self._border_swatch.set_hex_color(str(t["border"]))
        self._accent_swatch.set_hex_color(str(t["accent"]))
        self._alert_swatch.set_hex_color(str(t["danger"]))
        self._text_swatch.set_hex_color(str(t["text_primary"]))

    def _populate_modules_list(self) -> None:
        self._mod_list.clear()
        cfg_mods = self._config.get("modules", default={})
        enabled = set(cfg_mods.get("enabled", []))
        order = list(cfg_mods.get("order", []))
        discovered = self._loader.discovered if self._loader else {}

        all_ids = list(order)
        available = self._loader.available_ids if self._loader else set()
        for mid in sorted(available):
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
            self._text_swatch.hex_color,
            self._radius_spin.value(),
            self._shape_box.currentText() == "notch",
            text_muted=str(t["text_secondary"]),
            accent=self._accent_swatch.hex_color,
            alert=self._alert_swatch.hex_color,
            frame_top=str(t["background_alt"]),
            frame_bottom=str(t["surface"]),
            frame_border=self._border_swatch.hex_color,
        )

    def _import_theme(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import Theme JSON", "", "JSON Files (*.json)")
        if not path:
            return
        try:
            new_name = self._theme.import_theme(Path(path))
            self._populate_theme_picker(new_name)
            self._on_theme_selected(new_name)
            self._show_status(f"Imported theme '{new_name}'")
        except Exception as exc:
            log.debug("Could not import or select the theme", exc_info=True)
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
        except (OSError, TypeError, ValueError, RecursionError) as exc:
            log.debug("Could not export the theme", exc_info=True)
            QMessageBox.warning(self, "Export Failed", str(exc))

    def _show_status(self, message: str) -> None:
        self._status_lbl.setText(message)
        self._status_clear_timer.start()

    def _apply_and_save(self) -> None:
        cfg = copy.deepcopy(self._config.data)
        mon_data = self._monitor_box.currentData()
        cfg["general"]["monitor"] = mon_data if mon_data is not None else "primary"
        cfg["general"]["dock_side"] = self._dock_box.currentText()
        cfg["general"]["theme"] = str(self._theme_box.currentData() or "default")

        auto_start = self._autostart_chk.isChecked()
        cfg["general"]["auto_start"] = auto_start
        if installed():
            cfg["general"]["automatic_updates"] = self._updates_chk.isChecked()
        if auto_start != get_auto_start() and not set_auto_start(auto_start, _startup_command()):
            self._show_status("Windows could not change the startup setting")
            return

        cfg["behavior"]["hover_expand"] = self._hover_chk.isChecked()
        cfg["behavior"]["middle_click_play_pause"] = self._mid_click_chk.isChecked()
        cfg["behavior"]["scroll_invert"] = self._scroll_invert_chk.isChecked()
        cfg["behavior"]["scroll_wrap"] = self._scroll_wrap_chk.isChecked()
        cfg["behavior"]["remember_last_page"] = self._remember_page_chk.isChecked()
        cfg["behavior"]["auto_hide_fullscreen"] = self._autohide_chk.isChecked()
        cfg["behavior"]["auto_hide_mode"] = self._autohide_mode.currentText()
        cfg["behavior"]["scroll_smoothing"] = round(self._scroll_smoothing_spin.value(), 2)
        cfg["behavior"]["snap_strength"] = round(self._snap_strength_spin.value(), 2)

        cfg["indicators"]["privacy_dots"] = self._privacy_chk.isChecked()
        cfg["indicators"]["dnd_pill"] = self._dnd_chk.isChecked()
        cfg["indicators"]["lock_keys_pill"] = self._lock_keys_chk.isChecked()

        cfg["edge_line"]["length"] = self._el_len.value()
        cfg["edge_line"]["thickness"] = self._el_thick.value()
        cfg["edge_line"]["offset"] = self._el_offset.value()
        cfg["edge_line"]["color"] = self._el_color.text().strip() or DEFAULT_CONFIG["edge_line"]["color"]
        cfg["edge_line"]["hide_when_idle"] = self._el_hide_idle.isChecked()
        cfg["edge_line"]["reveal_delay_ms"] = self._el_reveal_delay.value()
        cfg["edge_line"]["collapse_delay_ms"] = self._el_collapse_delay.value()

        cfg["appearance"]["shape"] = self._shape_box.currentText()
        cfg["appearance"]["scale"] = round(self._scale_spin.value(), 2)
        cfg["appearance"]["offset_x"] = self._off_x_spin.value()
        cfg["appearance"]["offset_y"] = self._off_y_spin.value()

        cfg["sizes"]["compact_width"] = self._compact_w.value()
        cfg["sizes"]["compact_height"] = self._compact_h.value()
        cfg["sizes"]["expanded_width"] = self._exp_w.value()
        cfg["sizes"]["expanded_height"] = self._exp_h.value()
        cfg["sizes"]["corner_radius"] = self._radius_spin.value()

        cfg["animation"]["preset"] = self._preset_box.currentText()
        cfg["animation"]["speed"] = round(self._speed_spin.value(), 2)
        cfg["animation"]["stiffness"] = float(self._stiff_spin.value())
        cfg["animation"]["damping"] = float(self._damp_spin.value())
        cfg["animation"]["page_transition"] = str(self._page_transition_box.currentData() or "shared_axis_y")
        cfg["animation"]["reduce_motion"] = self._reduce_motion_box.currentText()
        cfg.setdefault("debug", {})["page_input"] = self._page_input_debug_chk.isChecked()
        cfg["debug"]["frame_stats"] = self._frame_stats_chk.isChecked()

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

        cfg["module_settings"].setdefault("sticky_notes", {})["palette"] = self._notes_palette_box.currentText()
        cfg["module_settings"].setdefault("media", {})["animations"] = self._media_animations_chk.isChecked()
        cfg["module_settings"]["media"]["equalizer"] = self._media_equalizer_chk.isChecked()
        cfg["module_settings"]["media"]["art_style"] = str(self._media_art_style_box.currentData() or "square")
        cfg["module_settings"].setdefault("system_stats", {})["sparklines"] = self._stats_sparklines_chk.isChecked()
        cfg["module_settings"].setdefault("clipboard", {})["persist_history"] = self._cb_persist_chk.isChecked()
        cfg["module_settings"]["lyrics"]["network_enabled"] = self._lyrics_net_chk.isChecked()
        cfg["module_settings"]["lyrics"]["sync_offset_ms"] = self._lyrics_offset_spin.value()
        cfg["module_settings"]["weather"]["network_enabled"] = self._weather_net_chk.isChecked()
        cfg["module_settings"]["weather"]["city"] = self._weather_city.text().strip() or "Local"
        cfg["module_settings"]["weather"]["latitude"] = self._weather_lat.value()
        cfg["module_settings"]["weather"]["longitude"] = self._weather_lon.value()

        for k, edit in self._hotkey_edits.items():
            cfg["hotkeys"][k] = edit.text().strip()

        theme_file = self._theme.themes_dir / f"{cfg['general']['theme']}.json"
        if theme_file.exists():
            t_data = copy.deepcopy(self._theme.data)
            t_data["background"] = self._bg_swatch.hex_color
            t_data["border"] = self._border_swatch.hex_color
            t_data["accent"] = self._accent_swatch.hex_color
            t_data["danger"] = self._alert_swatch.hex_color
            t_data["text_primary"] = self._text_swatch.hex_color
            atomic_write_text(theme_file, json.dumps(t_data, indent=2) + "\n")
            self._theme.load_theme(cfg["general"]["theme"], emit=True)

        self._config.save(cfg)
        self._bus.emit("config_reloaded", self._config.data)
        self._refresh_diagnostics()
        self._show_status("Saved & applied")

    def _reset_defaults(self) -> None:
        self._config.save(copy.deepcopy(DEFAULT_CONFIG))
        self._load_from_config()
        self._bus.emit("config_reloaded", self._config.data)
        self._show_status("Restored default settings")
