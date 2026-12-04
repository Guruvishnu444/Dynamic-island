"""Frameless, translucent, animated Dynamic Island shell window."""

from __future__ import annotations

from enum import Enum
from pathlib import Path
from typing import Any, Optional

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QPoint,
    QPropertyAnimation,
    QRect,
    QRectF,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QCursor,
    QDragEnterEvent,
    QDropEvent,
    QFont,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QRadialGradient,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from edge_island.core.activity_manager import Activity, ActivityManager
from edge_island.core.animator import IslandAnimator
from edge_island.core.config import ConfigManager
from edge_island.core.event_bus import EventBus
from edge_island.core.logger import get_logger
from edge_island.core.module_base import IslandModule
from edge_island.core.theme import ThemeManager, qcolor_from_hex
from edge_island.core.winutil import apply_tool_window_style
from edge_island.ui.widgets.icons import make_icon

log = get_logger("island_window")

GLOW_PAD = 22


class IslandState(str, Enum):
    HIDDEN = "hidden"
    IDLE = "idle"
    COMPACT = "compact"
    EXPANDED = "expanded"


class IslandWindow(QWidget):
    """Top-level frameless translucent pill/notch window with smooth morphing."""

    settings_requested = Signal()
    quit_requested = Signal()
    pause_toggled = Signal(bool)

    def __init__(
        self,
        config: ConfigManager,
        theme: ThemeManager,
        event_bus: EventBus,
        activity_manager: ActivityManager,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._theme = theme
        self._bus = event_bus
        self._activities = activity_manager

        self._state: IslandState = IslandState.IDLE
        self._pinned: bool = False
        self._paused: bool = False
        self._auto_hidden: bool = False
        self._manually_hidden: bool = False
        self._edge_tucked: bool = False
        self._menu_open: bool = False
        self._hovered: bool = False
        self._pressed: bool = False
        self._corner_radius: float = float(self._config.get("sizes", "corner_radius", default=18))
        self._pill_rect: QRectF = QRectF()
        self._tint_color: Optional[QColor] = None
        self._safe_mode_notice: str = ""

        self._modules: list[IslandModule] = []
        self._page_modules: list[IslandModule] = []
        self._page_hosts: list[QWidget] = []
        self._page_populated: set[int] = set()
        self._drag_start_x: Optional[int] = None
        self._drag_moved: bool = False

        self.setWindowTitle("Edge Island")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setMouseTracking(True)
        self.setAcceptDrops(True)

        self._animator = IslandAnimator(self)
        self._animator.frame_updated.connect(self._on_anim_frame)
        self._animator.finished.connect(self._on_anim_finished)

        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.timeout.connect(self._on_hover_timeout)

        self._collapse_timer = QTimer(self)
        self._collapse_timer.setSingleShot(True)
        self._collapse_timer.timeout.connect(self._on_collapse_timeout)

        self._edge_hide_timer = QTimer(self)
        self._edge_hide_timer.setSingleShot(True)
        self._edge_hide_timer.timeout.connect(self._on_edge_hide_timeout)

        self._edge_reveal_timer = QTimer(self)
        self._edge_reveal_timer.setSingleShot(True)
        self._edge_reveal_timer.timeout.connect(self._on_edge_reveal_timeout)

        self._edge_sensor_timer = QTimer(self)
        self._edge_sensor_timer.setInterval(90)
        self._edge_sensor_timer.timeout.connect(self._poll_edge_sensor)

        self._build_inner_ui()

        self._activities.active_changed.connect(self._on_activity_changed)
        self._bus.subscribe("config_reloaded", self._on_config_reloaded)
        self._bus.subscribe("theme_reloaded", self._on_theme_reloaded)
        self._bus.subscribe("media_tint_changed", self._on_media_tint_changed)

        self._apply_theme()
        self._configure_animator()
        if self._edge_hide_enabled():
            self._edge_tucked = True
            self._state = IslandState.IDLE
            self._hide_inner_contents()
            rect, radius = self._tucked_geometry(IslandState.IDLE)
            self._animator.snap(rect, radius, opacity=1.0)
            self.setWindowOpacity(1.0)
            self._edge_sensor_timer.start()
        else:
            self._snap_to_state(IslandState.IDLE)

    def _build_inner_ui(self) -> None:
        self._outer_layout = QVBoxLayout(self)
        self._outer_layout.setContentsMargins(GLOW_PAD, GLOW_PAD, GLOW_PAD, GLOW_PAD)
        self._outer_layout.setSpacing(0)

        self._container = QWidget(self)
        self._container.setObjectName("IslandContainer")
        self._container.setMouseTracking(True)
        self._outer_layout.addWidget(self._container)

        self._body_layout = QVBoxLayout(self._container)
        self._body_layout.setContentsMargins(12, 6, 12, 6)
        self._body_layout.setSpacing(4)

        # Idle view
        self._idle_widget = QWidget(self._container)
        self._idle_layout = QHBoxLayout(self._idle_widget)
        self._idle_layout.setContentsMargins(8, 0, 8, 0)
        self._idle_layout.setSpacing(8)
        self._idle_dot = QLabel("", self._idle_widget)
        self._idle_dot.setFixedSize(8, 8)
        self._idle_label = QLabel("Edge Island", self._idle_widget)
        self._idle_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        idle_font = QFont()
        idle_font.setWeight(QFont.Weight.DemiBold)
        self._idle_label.setFont(idle_font)
        self._idle_accessory: Optional[QWidget] = None
        self._mascot_widget: Optional[QWidget] = None
        self._idle_layout.addWidget(self._idle_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self._idle_layout.addWidget(self._idle_label, 1)

        # Compact view host
        self._compact_widget = QWidget(self._container)
        self._compact_layout = QHBoxLayout(self._compact_widget)
        self._compact_layout.setContentsMargins(6, 0, 6, 0)
        self._compact_layout.setSpacing(8)
        self._compact_fallback = QLabel("", self._compact_widget)
        self._compact_fallback.setFont(idle_font)
        self._compact_fallback.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._compact_layout.addWidget(self._compact_fallback, 1)
        self._compact_active_child: Optional[QWidget] = None

        # Expanded view host
        self._expanded_widget = QWidget(self._container)
        exp_lay = QVBoxLayout(self._expanded_widget)
        exp_lay.setContentsMargins(2, 0, 2, 2)
        exp_lay.setSpacing(8)

        # Expanded header: title + page dots + pin/settings
        self._expanded_header = QHBoxLayout()
        self._expanded_header.setContentsMargins(2, 0, 2, 0)
        self._expanded_header.setSpacing(6)

        self._page_title = QLabel("Edge Island", self._expanded_widget)
        title_font = QFont()
        title_font.setWeight(QFont.Weight.DemiBold)
        self._page_title.setFont(title_font)

        self._prev_page_btn = QPushButton("", self._expanded_widget)
        self._prev_page_btn.setProperty("flatHeader", True)
        self._prev_page_btn.setFixedSize(26, 26)
        self._prev_page_btn.setToolTip("Previous module page")
        self._prev_page_btn.clicked.connect(lambda: self.step_page(-1))

        self._dots_label = QLabel("•", self._expanded_widget)
        self._dots_label.setProperty("muted", True)
        self._dots_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._dots_label.setMinimumWidth(22)

        self._next_page_btn = QPushButton("", self._expanded_widget)
        self._next_page_btn.setProperty("flatHeader", True)
        self._next_page_btn.setFixedSize(26, 26)
        self._next_page_btn.setToolTip("Next module page")
        self._next_page_btn.clicked.connect(lambda: self.step_page(1))

        self._pin_btn = QPushButton("", self._expanded_widget)
        self._pin_btn.setProperty("flatHeader", True)
        self._pin_btn.setFixedSize(26, 26)
        self._pin_btn.setToolTip("Pin open")
        self._pin_btn.clicked.connect(self.toggle_pin)

        self._settings_btn = QPushButton("", self._expanded_widget)
        self._settings_btn.setProperty("flatHeader", True)
        self._settings_btn.setFixedSize(26, 26)
        self._settings_btn.setToolTip("Open Edge Island settings")
        self._settings_btn.clicked.connect(self.settings_requested.emit)

        self._expanded_header.addWidget(self._page_title, 1)
        self._expanded_header.addWidget(self._prev_page_btn)
        self._expanded_header.addWidget(self._dots_label)
        self._expanded_header.addWidget(self._next_page_btn)
        self._expanded_header.addWidget(self._pin_btn)
        self._expanded_header.addWidget(self._settings_btn)
        exp_lay.addLayout(self._expanded_header)

        self._header_divider = QFrame(self._expanded_widget)
        self._header_divider.setFrameShape(QFrame.Shape.HLine)
        self._header_divider.setFixedHeight(1)
        exp_lay.addWidget(self._header_divider)

        self._page_stack = QStackedWidget(self._expanded_widget)
        self._page_stack.currentChanged.connect(self._on_page_changed)
        exp_lay.addWidget(self._page_stack, 1)

        # Default empty page when no module provides expanded_view yet
        self._empty_page = QWidget(self._page_stack)
        empty_lay = QVBoxLayout(self._empty_page)
        empty_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_label = QLabel(
            "Edge Island Ready\nRight-click for themes, dock side, or settings.",
            self._empty_page,
        )
        self._empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_label.setWordWrap(True)
        empty_lay.addWidget(self._empty_label)
        self._page_stack.addWidget(self._empty_page)

        self._body_layout.addWidget(self._idle_widget)
        self._body_layout.addWidget(self._compact_widget)
        self._body_layout.addWidget(self._expanded_widget)

        self._compact_widget.hide()
        self._expanded_widget.hide()

        self._content_opacity = QGraphicsOpacityEffect(self._container)
        self._content_opacity.setOpacity(1.0)
        self._container.setGraphicsEffect(self._content_opacity)

        self._content_fade = QPropertyAnimation(self._content_opacity, b"opacity", self)
        self._content_fade.setDuration(150)
        self._content_fade.setEasingCurve(QEasingCurve.Type.OutCubic)

    @property
    def state(self) -> IslandState:
        return self._state

    @property
    def is_pinned(self) -> bool:
        return self._pinned

    def show(self) -> None:
        if self._paused or self._manually_hidden or (self._auto_hidden and self._state == IslandState.HIDDEN):
            return
        if self._edge_tucked:
            self._ensure_edge_sensor()
        super().show()

    def _hide_inner_contents(self) -> None:
        self._content_fade.stop()
        self._idle_widget.hide()
        self._compact_widget.hide()
        self._expanded_widget.hide()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        apply_tool_window_style(int(self.winId()), no_activate=not self._pinned)

    def set_safe_mode_notice(self, reason: str) -> None:
        self._safe_mode_notice = reason
        if reason:
            self._idle_label.setText("Safe Mode (Config Error)")
            self._idle_label.setToolTip(f"config.json fallback active: {reason}")
        else:
            self._idle_label.setToolTip("")
            self._refresh_idle_summary()

    def set_modules(self, modules: list[IslandModule]) -> None:
        """Register ordered modules and rebuild expanded page stack."""
        self._modules = modules
        self.rebuild_pages()
        self._refresh_idle_summary()

    def rebuild_pages(self) -> None:
        """Register lazy page hosts for modules; instantiate expanded_view() only on demand."""
        current_mod_id = None
        idx = self._page_stack.currentIndex()
        if 0 <= idx < len(self._page_modules):
            current_mod_id = self._page_modules[idx].id

        while self._page_stack.count() > 0:
            w = self._page_stack.widget(0)
            self._page_stack.removeWidget(w)
            if w is not self._empty_page:
                if w.layout():
                    while w.layout().count() > 0:
                        item = w.layout().takeAt(0)
                        if item.widget():
                            item.widget().setParent(None)
                w.deleteLater()

        self._page_modules.clear()
        self._page_hosts.clear()
        self._page_populated.clear()

        for mod in self._modules:
            if type(mod).expanded_view is IslandModule.expanded_view:
                continue
            host = QWidget(self._page_stack)
            lay = QVBoxLayout(host)
            lay.setContentsMargins(0, 0, 0, 0)
            self._page_modules.append(mod)
            self._page_hosts.append(host)
            self._page_stack.addWidget(host)

        if not self._page_modules:
            self._page_stack.addWidget(self._empty_page)
            self._page_title.setText("Edge Island")
            self._dots_label.setText("•")
            self._prev_page_btn.hide()
            self._next_page_btn.hide()
        else:
            target_idx = 0
            if current_mod_id:
                for i, m in enumerate(self._page_modules):
                    if m.id == current_mod_id:
                        target_idx = i
                        break
            self._page_stack.setCurrentIndex(target_idx)
            multi = len(self._page_modules) > 1
            self._prev_page_btn.setVisible(multi)
            self._next_page_btn.setVisible(multi)
            self._on_page_changed(target_idx)

    def _ensure_page_populated(self, idx: int) -> None:
        if idx in self._page_populated or not (0 <= idx < len(self._page_modules)):
            return
        mod = self._page_modules[idx]
        host = self._page_hosts[idx]
        try:
            view = mod.expanded_view()
        except Exception:
            log.exception("Module '%s' expanded_view() failed", mod.id)
            view = None
        if view is not None:
            host.layout().addWidget(view)
            self._page_populated.add(idx)

    def step_page(self, delta: int) -> None:
        count = len(self._page_modules)
        if count <= 1:
            return
        nxt = (self._page_stack.currentIndex() + delta) % count
        self._page_stack.setCurrentIndex(nxt)
        self._bus.emit("island_interacted", "page_step")

    def show_module_page(self, module_id: str) -> None:
        """Switch expanded view to a specific module ID and expand."""
        for i, m in enumerate(self._page_modules):
            if m.id == module_id:
                self._page_stack.setCurrentIndex(i)
                break
        self.set_state(IslandState.EXPANDED)

    def toggle_pin(self) -> None:
        self._pinned = not self._pinned
        self._sync_header_icons()
        self._pin_btn.setToolTip("Unpin" if self._pinned else "Pin open")
        apply_tool_window_style(int(self.winId()), no_activate=not self._pinned)
        if self._pinned:
            self._edge_hide_timer.stop()
            self._collapse_timer.stop()
            self.set_state(IslandState.EXPANDED)
            self.activateWindow()
        else:
            self._collapse_after_leave()

    def toggle_visible(self) -> None:
        if self._state == IslandState.HIDDEN or not self.isVisible() or self._edge_tucked:
            self._auto_hidden = False
            self._manually_hidden = False
            if self._edge_tucked:
                target = IslandState.COMPACT if self._activities.current else IslandState.EXPANDED
                self._reveal_from_edge(target)
            else:
                target = IslandState.COMPACT if self._activities.current else IslandState.IDLE
                super().show()
                self.set_state(target)
        else:
            self._pinned = False
            self._manually_hidden = True
            self._edge_tucked = False
            self._edge_sensor_timer.stop()
            self._edge_hide_timer.stop()
            self._edge_reveal_timer.stop()
            self.set_state(IslandState.HIDDEN)

    def set_auto_hidden(self, hidden: bool) -> None:
        """Used by fullscreen smart auto-hide."""
        if hidden == self._auto_hidden:
            return
        self._auto_hidden = hidden
        if hidden:
            self._pinned = False
            self._hover_timer.stop()
            self._collapse_timer.stop()
            self._edge_hide_timer.stop()
            self._edge_reveal_timer.stop()
            self._edge_sensor_timer.stop()
            mode = self._config.get("behavior", "auto_hide_mode", default="hide")
            if mode == "minimal":
                self._edge_tucked = False
                self.set_state(IslandState.IDLE)
            else:
                self._edge_tucked = False
                self.set_state(IslandState.HIDDEN)
        else:
            if self._paused or self._manually_hidden:
                return
            if self._activities.current:
                self._reveal_from_edge(IslandState.COMPACT)
            elif self._edge_hide_enabled():
                self._snap_tucked_hidden()
            else:
                super().show()
                self.set_state(IslandState.IDLE)

    def set_paused(self, paused: bool) -> None:
        self._paused = paused
        self.pause_toggled.emit(paused)
        self._bus.emit("island_paused", paused)
        if paused:
            self._pinned = False
            self._edge_tucked = False
            self._edge_sensor_timer.stop()
            self._edge_hide_timer.stop()
            self._edge_reveal_timer.stop()
            self.set_state(IslandState.HIDDEN)
        else:
            self._manually_hidden = False
            if self._activities.current:
                self._reveal_from_edge(IslandState.COMPACT)
            elif self._edge_hide_enabled():
                self._snap_tucked_hidden()
            else:
                super().show()
                self.set_state(IslandState.IDLE)

    def set_state(self, new_state: IslandState) -> None:
        if (
            new_state == self._state
            and not self._edge_tucked
            and self.isVisible() != (new_state == IslandState.HIDDEN)
        ):
            return

        if new_state == IslandState.HIDDEN:
            self._state = new_state
            self._bus.emit("island_state_changed", new_state.value)
            self._edge_hide_timer.stop()
            self._edge_reveal_timer.stop()
            if not self._edge_tucked:
                self._edge_sensor_timer.stop()
            self._animator.stop()
            self.hide()
            return

        was_tucked = self._edge_tucked
        prev_state = self._state
        self._edge_tucked = False
        self._edge_sensor_timer.stop()
        self._edge_reveal_timer.stop()
        if new_state != IslandState.IDLE:
            self._edge_hide_timer.stop()

        self._state = new_state
        self._bus.emit("island_edge_tucked", False)
        self._bus.emit("island_state_changed", new_state.value)

        if was_tucked:
            tuck_rect, tuck_radius = self._tucked_geometry(new_state)
            self._animator.snap(tuck_rect, tuck_radius, opacity=1.0)
            self.setWindowOpacity(1.0)

        if not self.isVisible():
            super().show()

        self._sync_content_visibility(new_state, fade=True)
        rect, radius = self._target_geometry(new_state)
        is_collapsing = (prev_state == IslandState.EXPANDED and new_state != IslandState.EXPANDED)
        if is_collapsing:
            dur = min(220, int(self._config.get("animation", "duration_ms", default=260)))
            self._animator.animate_to(rect, radius, opacity=1.0, duration_ms=dur, easing="OutCubic")
        else:
            self._animator.animate_to(rect, radius, opacity=1.0)

        if new_state == IslandState.IDLE and self._edge_hide_enabled() and not self._pinned:
            self._schedule_edge_hide()

    def _snap_to_state(self, state: IslandState) -> None:
        self._state = state
        if state == IslandState.HIDDEN:
            self.hide()
            return
        self._sync_content_visibility(state, fade=False)
        rect, radius = self._target_geometry(state)
        self._animator.snap(rect, radius, opacity=1.0)
        self.setWindowOpacity(1.0)

    def _sync_content_visibility(self, state: IslandState, fade: bool = True) -> None:
        self._mount_mascot_for_state(state)
        if state == IslandState.IDLE:
            self._idle_widget.show()
            self._compact_widget.hide()
            self._expanded_widget.hide()
            self._body_layout.setContentsMargins(10, 4, 10, 4)
        elif state == IslandState.COMPACT:
            self._idle_widget.hide()
            self._compact_widget.show()
            self._expanded_widget.hide()
            self._body_layout.setContentsMargins(12, 5, 12, 5)
        elif state == IslandState.EXPANDED:
            self._ensure_page_populated(self._page_stack.currentIndex())
            self._idle_widget.hide()
            self._compact_widget.hide()
            self._expanded_widget.show()
            self._body_layout.setContentsMargins(14, 10, 14, 10)

        if fade:
            self._content_fade.stop()
            self._content_opacity.setOpacity(0.25)
            self._content_fade.setStartValue(0.25)
            self._content_fade.setEndValue(1.0)
            self._content_fade.start()
        else:
            self._content_fade.stop()
            self._content_opacity.setOpacity(1.0)

    def _target_screen(self):
        screens = QApplication.screens()
        if not screens:
            return None
        idx = int(self._config.get("general", "monitor", default=0))
        if 0 <= idx < len(screens):
            return screens[idx]
        return QApplication.primaryScreen() or screens[0]

    def _target_geometry(self, state: IslandState) -> tuple[QRectF, float]:
        screen = self._target_screen()
        s_geom = screen.geometry() if screen else QRect(0, 0, 1920, 1080)

        dock_side = self._config.get("general", "dock_side", default="top")
        notch = bool(self._config.get("general", "notch_style", default=False))
        offset = 0 if notch else int(self._config.get("general", "edge_offset", default=8))

        sizes = self._config.get("sizes", default={})
        if state == IslandState.IDLE:
            w = float(sizes.get("idle_width", 164))
            h = float(sizes.get("idle_height", 32))
        elif state == IslandState.COMPACT:
            w = float(sizes.get("compact_width", 290))
            h = float(sizes.get("compact_height", 42))
        else:
            w = float(sizes.get("expanded_width", 440))
            h = float(sizes.get("expanded_height", 230))

        # Clamp to screen bounds
        w = min(w, float(s_geom.width() - 32))
        h = min(h, float(s_geom.height() - 32))

        if dock_side == "top":
            x = s_geom.x() + (s_geom.width() - w) / 2.0
            y = float(s_geom.y() + offset)
        elif dock_side == "bottom":
            x = s_geom.x() + (s_geom.width() - w) / 2.0
            y = float(s_geom.y() + s_geom.height() - h - offset)
        elif dock_side == "left":
            x = float(s_geom.x() + offset)
            y = s_geom.y() + (s_geom.height() - h) / 2.0
        else:  # right
            x = float(s_geom.x() + s_geom.width() - w - offset)
            y = s_geom.y() + (s_geom.height() - h) / 2.0

        radius = float(
            sizes.get("notch_radius", 16) if notch else sizes.get("corner_radius", 18)
        )
        radius = min(radius, w / 2.0, h / 2.0)
        return QRectF(x, y, w, h), radius

    def _tucked_geometry(self, _state: IslandState) -> tuple[QRectF, float]:
        screen = self._target_screen()
        s_geom = screen.geometry() if screen else QRect(0, 0, 1920, 1080)
        dock_side = self._config.get("general", "dock_side", default="top")
        sizes = self._config.get("sizes", default={})
        length = float(sizes.get("edge_line_length", 116))
        thick = float(sizes.get("edge_line_thickness", 5))
        inset = 1.0

        if dock_side == "top":
            w = min(length, float(s_geom.width() - 32))
            h = thick
            x = s_geom.x() + (s_geom.width() - w) / 2.0
            y = float(s_geom.y()) + inset
        elif dock_side == "bottom":
            w = min(length, float(s_geom.width() - 32))
            h = thick
            x = s_geom.x() + (s_geom.width() - w) / 2.0
            y = float(s_geom.y() + s_geom.height()) - h - inset
        elif dock_side == "left":
            w = thick
            h = min(length, float(s_geom.height() - 32))
            x = float(s_geom.x()) + inset
            y = s_geom.y() + (s_geom.height() - h) / 2.0
        else:  # right
            w = thick
            h = min(length, float(s_geom.height() - 32))
            x = float(s_geom.x() + s_geom.width()) - w - inset
            y = s_geom.y() + (s_geom.height() - h) / 2.0

        radius = min(w, h) / 2.0
        return QRectF(x, y, w, h), radius

    def _edge_trigger_rect(self) -> QRect:
        screen = self._target_screen()
        s_geom = screen.geometry() if screen else QRect(0, 0, 1920, 1080)
        dock_side = self._config.get("general", "dock_side", default="top")
        sizes = self._config.get("sizes", default={})
        thickness = int(self._config.get("behavior", "edge_trigger_zone_px", default=8))
        line_len = int(sizes.get("edge_line_length", 116))

        if dock_side in ("top", "bottom"):
            span = max(line_len + 36, 160)
            span = min(span, max(80, s_geom.width() - 16))
            x = s_geom.x() + (s_geom.width() - span) // 2
            y = s_geom.y() if dock_side == "top" else (s_geom.y() + s_geom.height() - thickness)
            return QRect(x, y, span, thickness)

        span = max(line_len + 36, 160)
        span = min(span, max(80, s_geom.height() - 16))
        y = s_geom.y() + (s_geom.height() - span) // 2
        x = s_geom.x() if dock_side == "left" else (s_geom.x() + s_geom.width() - thickness)
        return QRect(x, y, thickness, span)

    def _edge_hide_enabled(self) -> bool:
        return bool(self._config.get("behavior", "edge_hide_when_idle", default=True))

    def _ensure_edge_sensor(self) -> None:
        if (
            self._edge_tucked
            and self._edge_hide_enabled()
            and not self._paused
            and not self._auto_hidden
            and not self._manually_hidden
        ):
            if not self._edge_sensor_timer.isActive():
                self._edge_sensor_timer.start()
        else:
            self._edge_sensor_timer.stop()

    def _is_cursor_interacting(self) -> bool:
        if self._pinned or self._menu_open or self._drag_start_x is not None:
            return True
        gpos = QCursor.pos()
        if self._edge_trigger_rect().contains(gpos):
            return True
        if self.isVisible():
            local = self.mapFromGlobal(gpos)
            if self._point_in_pill(local, margin=10):
                return True
        return False

    def _schedule_edge_hide(self, delay_override_ms: Optional[int] = None) -> None:
        if (
            not self._edge_hide_enabled()
            or self._edge_tucked
            or self._pinned
            or self._menu_open
            or self._state != IslandState.IDLE
            or self._activities.current is not None
        ):
            return
        delay = (
            delay_override_ms
            if delay_override_ms is not None
            else int(self._config.get("behavior", "edge_hide_delay_ms", default=900))
        )
        self._edge_hide_timer.start(delay)

    def _on_edge_hide_timeout(self) -> None:
        if (
            not self._edge_hide_enabled()
            or self._edge_tucked
            or self._pinned
            or self._menu_open
            or self._state != IslandState.IDLE
            or self._activities.current is not None
        ):
            return
        if self._is_cursor_interacting():
            self._schedule_edge_hide(400)
            return
        self._tuck_to_edge()

    def _tuck_to_edge(self) -> None:
        if self._edge_tucked:
            return
        self._edge_tucked = True
        self._bus.emit("island_edge_tucked", True)
        self._hovered = False
        self._pressed = False
        self._hover_timer.stop()
        self._collapse_timer.stop()
        self._hide_inner_contents()
        rect, radius = self._tucked_geometry(IslandState.IDLE)
        dur = min(230, int(self._config.get("animation", "duration_ms", default=260)))
        self._animator.animate_to(rect, radius, opacity=1.0, duration_ms=dur, easing="OutCubic")

    def _snap_tucked_hidden(self) -> None:
        self._edge_hide_timer.stop()
        self._edge_reveal_timer.stop()
        self._edge_tucked = True
        self._state = IslandState.IDLE
        self._hovered = False
        self._pressed = False
        self._hide_inner_contents()
        rect, radius = self._tucked_geometry(IslandState.IDLE)
        self._animator.snap(rect, radius, opacity=1.0)
        self.setWindowOpacity(1.0)
        if not (self._paused or self._auto_hidden or self._manually_hidden):
            super().show()
        self._ensure_edge_sensor()

    def _poll_edge_sensor(self) -> None:
        if (
            not self._edge_tucked
            or not self._edge_hide_enabled()
            or self._paused
            or self._auto_hidden
            or self._manually_hidden
        ):
            self._edge_sensor_timer.stop()
            return
        if self._edge_trigger_rect().contains(QCursor.pos()):
            if not self._edge_reveal_timer.isActive():
                delay = int(self._config.get("behavior", "edge_reveal_delay_ms", default=50))
                if delay <= 0:
                    self._on_edge_reveal_timeout()
                else:
                    self._edge_reveal_timer.start(delay)
        else:
            self._edge_reveal_timer.stop()

    def _on_edge_reveal_timeout(self) -> None:
        if not self._edge_tucked or self._paused or self._auto_hidden or self._manually_hidden:
            return
        if not self._edge_trigger_rect().contains(QCursor.pos()) and not self._point_in_pill(
            self.mapFromGlobal(QCursor.pos()), margin=8
        ):
            return
        if self._activities.current:
            target = IslandState.COMPACT
        elif self._config.get("behavior", "hover_expand", default=True):
            target = IslandState.EXPANDED
        else:
            target = IslandState.IDLE
        self._reveal_from_edge(target)

    def _reveal_from_edge(self, target: IslandState) -> None:
        if self._paused or self._auto_hidden or self._manually_hidden:
            return
        self.set_state(target)

    def _on_anim_frame(self, pill_rect: QRectF, radius: float, opacity: float) -> None:
        self._corner_radius = radius
        win_x = int(round(pill_rect.x())) - GLOW_PAD
        win_y = int(round(pill_rect.y())) - GLOW_PAD
        win_w = int(round(pill_rect.width())) + GLOW_PAD * 2
        win_h = int(round(pill_rect.height())) + GLOW_PAD * 2
        self.setGeometry(win_x, win_y, win_w, win_h)
        self._pill_rect = QRectF(GLOW_PAD, GLOW_PAD, pill_rect.width(), pill_rect.height())
        self.setWindowOpacity(opacity)
        self.update()

    def _on_anim_finished(self) -> None:
        if self._edge_tucked:
            self._ensure_edge_sensor()
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        if self._pill_rect.isEmpty():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = self._pill_rect
        r = self._corner_radius
        dock_side = self._config.get("general", "dock_side", default="top")
        notch = bool(self._config.get("general", "notch_style", default=False))

        # Slim resting edge line handle rendering
        if self._edge_tucked:
            line_r = min(rect.width(), rect.height()) / 2.0
            line_path = QPainterPath()
            line_path.addRoundedRect(rect, line_r, line_r)

            glow_base = self._effective_glow_color()
            for spread, alpha in ((4.0, 22), (2.0, 40)):
                g_path = QPainterPath()
                g_rect = rect.adjusted(-spread, -spread * 0.6, spread, spread * 0.6)
                g_path.addRoundedRect(g_rect, min(g_rect.width(), g_rect.height()) / 2.0, min(g_rect.width(), g_rect.height()) / 2.0)
                gc = QColor(glow_base)
                gc.setAlpha(alpha)
                painter.fillPath(g_path, gc)

            base_line = self._blend_colors(
                self._theme.color("background_alt", 0.92),
                self._theme.color("accent", 0.92),
                0.55 if self._hovered else 0.34,
            )
            painter.fillPath(line_path, base_line)
            rim = self._blend_colors(self._theme.color("border", 0.9), self._theme.color("accent"), 0.45)
            painter.setPen(QPen(rim, 0.9))
            painter.drawPath(line_path)
            return

        path = self._build_shell_path(rect, r, dock_side, notch)

        # Soft Windows 11 elevation shadow + optional subtle ambient glow
        is_light = self._theme.is_light()
        glow_enabled = bool(self._config.get("animation", "glow_enabled", default=True))
        glow_base = self._effective_glow_color()
        shadow = self._theme.color("shadow_color", 0.35)
        for step in range(4, 0, -1):
            spread = step * 3.0
            y_shift = step * 1.4
            glow_path = self._build_shell_path(
                rect.adjusted(-spread, -spread * 0.55 + y_shift, spread, spread + y_shift),
                r + spread * 0.55,
                dock_side,
                notch,
            )
            if glow_enabled and step <= 2 and (not is_light or self._tint_color is not None):
                c = QColor(glow_base)
                c.setAlpha(20 if step == 1 else 12)
            else:
                c = QColor(shadow)
                c.setAlpha((26 if step == 1 else 16) if is_light else (22 if step <= 2 else 12))
            painter.fillPath(glow_path, c)

        # Main pill background gradient
        opacity = float(self._theme.data.get("opacity", 0.94))
        bg1 = self._theme.color("background", opacity)
        bg2 = self._theme.color("background_alt", opacity)
        grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        grad.setColorAt(0.0, bg1)
        grad.setColorAt(1.0, bg2)
        painter.fillPath(path, grad)

        # Subtle album-art tint wash
        if self._tint_color is not None:
            strength = float(self._theme.data.get("album_tint_strength", 0.45))
            tint = QColor(self._tint_color)
            tint.setAlphaF(max(0.0, min(0.30, strength * 0.22)))
            radial = QRadialGradient(rect.center(), max(rect.width(), rect.height()) * 0.72)
            radial.setColorAt(0.0, tint)
            radial.setColorAt(1.0, QColor(0, 0, 0, 0))
            painter.save()
            painter.setClipPath(path)
            painter.fillRect(rect, radial)
            painter.restore()

        # Subtle hover / press highlight & specular inner rim
        painter.save()
        painter.setClipPath(path)
        if self._pressed:
            press_tint = self._theme.color("accent", 0.14)
            painter.fillRect(rect, press_tint)
        elif self._hovered and self._state != IslandState.EXPANDED:
            hover_tint = QColor(0, 0, 0, 12) if is_light else QColor(255, 255, 255, 14)
            painter.fillRect(rect, hover_tint)

        rim_alpha = (165 if self._hovered else 130) if is_light else (36 if self._hovered else 22)
        rim_color = QColor(255, 255, 255, rim_alpha)
        painter.setPen(QPen(rim_color, 1.0))
        painter.drawPath(
            self._build_shell_path(rect.adjusted(1.0, 1.0, -1.0, -1.0), max(2.0, r - 1.0), dock_side, notch)
        )
        painter.restore()

        # Crisp outer border
        border_color = self._theme.color("border", 0.92 if self._hovered else 0.85)
        if self._tint_color is not None:
            border_color = self._blend_colors(border_color, self._tint_color, 0.35)
        if self._hovered:
            border_color = self._blend_colors(border_color, self._theme.color("accent"), 0.38)
        painter.setPen(QPen(border_color, 1.25 if self._hovered else 1.1))
        painter.drawPath(path)

    def _build_shell_path(
        self, rect: QRectF, r: float, dock_side: str, notch: bool
    ) -> QPainterPath:
        path = QPainterPath()
        if not notch:
            path.addRoundedRect(rect, r, r)
            return path

        x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
        r = min(r, w / 2.0, h / 2.0)
        if dock_side == "top":
            path.moveTo(x, y)
            path.lineTo(x + w, y)
            path.lineTo(x + w, y + h - r)
            path.quadTo(x + w, y + h, x + w - r, y + h)
            path.lineTo(x + r, y + h)
            path.quadTo(x, y + h, x, y + h - r)
            path.closeSubpath()
        elif dock_side == "bottom":
            path.moveTo(x, y + h)
            path.lineTo(x, y + r)
            path.quadTo(x, y, x + r, y)
            path.lineTo(x + w - r, y)
            path.quadTo(x + w, y, x + w, y + r)
            path.lineTo(x + w, y + h)
            path.closeSubpath()
        elif dock_side == "left":
            path.moveTo(x, y)
            path.lineTo(x + w - r, y)
            path.quadTo(x + w, y, x + w, y + r)
            path.lineTo(x + w, y + h - r)
            path.quadTo(x + w, y + h, x + w - r, y + h)
            path.lineTo(x, y + h)
            path.closeSubpath()
        else:  # right
            path.moveTo(x + w, y)
            path.lineTo(x + w, y + h)
            path.lineTo(x + r, y + h)
            path.quadTo(x, y + h, x, y + h - r)
            path.lineTo(x, y + r)
            path.quadTo(x, y, x + r, y)
            path.closeSubpath()
        return path

    def _effective_glow_color(self) -> QColor:
        base = self._theme.color("glow_color")
        if self._tint_color is None:
            return base
        strength = float(self._theme.data.get("album_tint_strength", 0.45))
        return self._blend_colors(base, self._tint_color, strength)

    @staticmethod
    def _blend_colors(c1: QColor, c2: QColor, t: float) -> QColor:
        t = max(0.0, min(1.0, t))
        return QColor(
            int(c1.red() * (1 - t) + c2.red() * t),
            int(c1.green() * (1 - t) + c2.green() * t),
            int(c1.blue() * (1 - t) + c2.blue() * t),
            int(c1.alpha() * (1 - t) + c2.alpha() * t),
        )

    def _point_in_pill(self, pos: QPoint, margin: int = 4) -> bool:
        return self._pill_rect.adjusted(-margin, -margin, margin, margin).contains(
            float(pos.x()), float(pos.y())
        )

    def _set_hovered(self, hovered: bool) -> None:
        if hovered != self._hovered:
            self._hovered = hovered
            self._bus.emit("island_hover_changed", hovered)
            self.update()

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        self._collapse_timer.stop()
        self._edge_hide_timer.stop()
        if self._edge_tucked:
            self._set_hovered(True)
            target = (
                IslandState.COMPACT
                if self._activities.current
                else (IslandState.EXPANDED if self._config.get("behavior", "hover_expand", default=True) else IslandState.IDLE)
            )
            self._reveal_from_edge(target)
            return
        in_pill = self._point_in_pill(event.position().toPoint())
        self._set_hovered(in_pill)
        if in_pill:
            self._schedule_hover_expand()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        super().mouseMoveEvent(event)
        if self._edge_tucked:
            self._set_hovered(True)
            target = (
                IslandState.COMPACT
                if self._activities.current
                else (IslandState.EXPANDED if self._config.get("behavior", "hover_expand", default=True) else IslandState.IDLE)
            )
            self._reveal_from_edge(target)
            return
        if self._drag_start_x is not None and self._state == IslandState.EXPANDED:
            dx = int(event.position().x()) - self._drag_start_x
            if abs(dx) > 48:
                self._drag_moved = True
                self.step_page(-1 if dx > 0 else 1)
                self._drag_start_x = int(event.position().x())
            return

        in_pill = self._point_in_pill(event.position().toPoint())
        self._set_hovered(in_pill)
        if in_pill:
            self._collapse_timer.stop()
            self._edge_hide_timer.stop()
            self._schedule_hover_expand()
        elif not self._pinned and self._state == IslandState.EXPANDED:
            self._hover_timer.stop()
            self._collapse_after_leave()

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        self._hover_timer.stop()
        self._set_hovered(False)
        if self._pressed:
            self._pressed = False
            self.update()
        if not self._pinned and not self._menu_open:
            if self._state == IslandState.EXPANDED:
                self._collapse_after_leave()
            elif self._state == IslandState.IDLE:
                self._schedule_edge_hide()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if not self._point_in_pill(event.position().toPoint()):
            super().mousePressEvent(event)
            return

        if event.button() == Qt.MouseButton.MiddleButton:
            if self._config.get("behavior", "middle_click_play_pause", default=True):
                self._bus.emit("media_action", "play_pause")
                self._bus.emit("island_interacted", "middle_click")
            event.accept()
            return

        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            self._bus.emit("island_interacted", "click")
            self.update()
            if self._state == IslandState.EXPANDED:
                self._drag_start_x = int(event.position().x())
                self._drag_moved = False
            elif self._config.get("behavior", "click_to_pin", default=True):
                self._pressed = False
                self.toggle_pin()
            event.accept()
            return

        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._pressed:
            self._pressed = False
            self.update()
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._drag_start_x is not None
        ):
            was_drag = self._drag_moved
            self._drag_start_x = None
            self._drag_moved = False
            if not was_drag and self._state == IslandState.EXPANDED:
                # Clicking header/empty area toggles pin if click_to_pin is enabled
                if self._config.get("behavior", "click_to_pin", default=True):
                    self.toggle_pin()
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if not self._point_in_pill(event.position().toPoint()):
            super().wheelEvent(event)
            return
        if self._config.get("behavior", "scroll_volume", default=True):
            delta = event.angleDelta().y()
            if delta != 0:
                step = int(self._config.get("behavior", "scroll_step", default=4))
                self._bus.emit("volume_delta", step if delta > 0 else -step)
                self._bus.emit("island_interacted", "scroll")
                event.accept()
                return
        super().wheelEvent(event)

    def contextMenuEvent(self, event) -> None:
        if not self._point_in_pill(event.pos()):
            return
        self._menu_open = True
        self._collapse_timer.stop()
        menu = QMenu(self)

        pin_act = menu.addAction("Unpin Island" if self._pinned else "Pin Island Open")
        pin_act.triggered.connect(self.toggle_pin)

        dock_menu = menu.addMenu("Dock Side")
        current_side = self._config.get("general", "dock_side", default="top")
        for side in ("top", "bottom", "left", "right"):
            act = dock_menu.addAction(side.capitalize())
            act.setCheckable(True)
            act.setChecked(side == current_side)
            act.triggered.connect(lambda _=False, s=side: self._set_dock_side(s))

        notch_act = menu.addAction("Notch Style (Merge Edge)")
        notch_act.setCheckable(True)
        notch_act.setChecked(bool(self._config.get("general", "notch_style", default=False)))
        notch_act.triggered.connect(
            lambda checked: self._config.set_value(checked, "general", "notch_style")
        )

        edge_hide_act = menu.addAction("Hide at Edge When Idle")
        edge_hide_act.setCheckable(True)
        edge_hide_act.setChecked(self._edge_hide_enabled())
        edge_hide_act.triggered.connect(
            lambda checked: self._config.set_value(checked, "behavior", "edge_hide_when_idle")
        )

        mascot_act = menu.addAction("Show Buddy Character")
        mascot_act.setCheckable(True)
        mascot_act.setChecked(
            bool(self._config.get("module_settings", "mascot", "enabled", default=True))
        )
        mascot_act.triggered.connect(
            lambda checked: self._config.set_value(checked, "module_settings", "mascot", "enabled")
        )

        theme_menu = menu.addMenu("Theme")
        active_theme = self._config.get("general", "theme", default="default")
        for tname in self._theme.available_themes():
            act = theme_menu.addAction(tname)
            act.setCheckable(True)
            act.setChecked(tname == active_theme)
            act.triggered.connect(lambda _=False, tn=tname: self._set_theme(tn))

        menu.addSeparator()
        pause_act = menu.addAction("Resume Island" if self._paused else "Pause / Hide Island")
        pause_act.triggered.connect(lambda: self.set_paused(not self._paused))

        settings_act = menu.addAction("Settings...")
        settings_act.triggered.connect(self.settings_requested.emit)

        reload_act = menu.addAction("Reload config.json")
        reload_act.triggered.connect(lambda: self._config.load(initial=False))

        menu.addSeparator()
        quit_act = menu.addAction("Quit Edge Island")
        quit_act.triggered.connect(self.quit_requested.emit)

        menu.exec(event.globalPos())
        self._menu_open = False
        if not self._pinned and not self.underMouse() and self._state == IslandState.EXPANDED:
            self._collapse_after_leave()

    def changeEvent(self, event: QEvent) -> None:
        if (
            event.type() == QEvent.Type.ActivationChange
            and not self.isActiveWindow()
            and self._pinned
            and not self._menu_open
        ):
            self._pinned = False
            self._sync_header_icons()
            apply_tool_window_style(int(self.winId()), no_activate=True)
            target = IslandState.COMPACT if self._activities.current else IslandState.IDLE
            self.set_state(target)
        super().changeEvent(event)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            if self._state != IslandState.EXPANDED:
                self.set_state(IslandState.EXPANDED)

    def dropEvent(self, event: QDropEvent) -> None:
        if event.mimeData().hasUrls():
            paths = [u.toLocalFile() or u.toString() for u in event.mimeData().urls()]
            self._bus.emit("files_dropped", paths)
            event.acceptProposedAction()

    def _schedule_hover_expand(self) -> None:
        if not self._config.get("behavior", "hover_expand", default=True):
            return
        if self._state == IslandState.EXPANDED or self._hover_timer.isActive():
            return
        delay = int(self._config.get("behavior", "hover_delay_ms", default=200))
        self._hover_timer.start(delay)

    def _on_hover_timeout(self) -> None:
        if self._auto_hidden or self._paused:
            return
        gpos = self.cursor().pos()
        local = self.mapFromGlobal(gpos)
        if self._point_in_pill(local) or self._edge_trigger_rect().contains(gpos):
            self.set_state(IslandState.EXPANDED)

    def _collapse_after_leave(self) -> None:
        if self._pinned or self._menu_open:
            return
        delay = int(self._config.get("behavior", "collapse_delay_ms", default=380))
        self._collapse_timer.start(delay)

    def _on_collapse_timeout(self) -> None:
        if self._pinned or self._menu_open or self._state != IslandState.EXPANDED:
            return
        gpos = self.cursor().pos()
        local = self.mapFromGlobal(gpos)
        if self._point_in_pill(local, margin=8) or self._edge_trigger_rect().contains(gpos):
            return
        if self._activities.current:
            self.set_state(IslandState.COMPACT)
        elif self._edge_hide_enabled():
            self._tuck_to_edge()
        else:
            self.set_state(IslandState.IDLE)

    def _on_activity_changed(self, activity: Optional[Activity]) -> None:
        # Clear old compact child
        if self._compact_active_child is not None:
            self._compact_layout.removeWidget(self._compact_active_child)
            self._compact_active_child.hide()
            self._compact_active_child = None

        if activity is None:
            self._compact_fallback.setText("")
            self._compact_fallback.show()
            if not self._pinned and self._state == IslandState.COMPACT:
                self.set_state(IslandState.IDLE)
            return

        widget = activity.compact_widget
        if widget is None and activity.widget_factory is not None:
            try:
                widget = activity.widget_factory()
            except Exception:
                log.exception("Failed creating compact widget for activity '%s'", activity.id)
                widget = None

        if widget is not None:
            self._compact_fallback.hide()
            widget.setParent(self._compact_widget)
            self._compact_layout.addWidget(widget)
            widget.show()
            self._compact_active_child = widget
        else:
            text = activity.title
            if activity.subtitle:
                text = f"{activity.title} · {activity.subtitle}" if activity.title else activity.subtitle
            max_w = max(120, int(self._config.get("sizes", "compact_width", default=290)) - 36)
            elided = self._compact_fallback.fontMetrics().elidedText(
                text, Qt.TextElideMode.ElideRight, max_w
            )
            self._compact_fallback.setText(elided)
            self._compact_fallback.setToolTip(text)
            self._compact_fallback.show()

        if activity.tint_color:
            self._tint_color = qcolor_from_hex(activity.tint_color)

        if self._state == IslandState.COMPACT and not self._edge_tucked:
            self._content_fade.stop()
            self._content_opacity.setOpacity(0.45)
            self._content_fade.setStartValue(0.45)
            self._content_fade.setEndValue(1.0)
            self._content_fade.start()

        if (
            not self._paused
            and not self._auto_hidden
            and not self._manually_hidden
            and (self._state == IslandState.IDLE or self._edge_tucked)
        ):
            self.set_state(IslandState.COMPACT)
        self.update()

    def _on_media_tint_changed(self, _event: str, color_hex: Any) -> None:
        if isinstance(color_hex, str) and color_hex:
            self._tint_color = qcolor_from_hex(color_hex)
        else:
            self._tint_color = None
        self.update()

    def _on_page_changed(self, idx: int) -> None:
        if 0 <= idx < len(self._page_modules):
            if self._state == IslandState.EXPANDED:
                self._ensure_page_populated(idx)
            mod = self._page_modules[idx]
            self._page_title.setText(mod.name)
            dots = " ".join("●" if i == idx else "○" for i in range(len(self._page_modules)))
            self._dots_label.setText(dots)
        else:
            self._page_title.setText("Edge Island")
            self._dots_label.setText("•")

    def _refresh_idle_summary(self) -> None:
        if self._safe_mode_notice:
            return
        accent = self._theme.data.get("accent", "#5B8CFF")
        self._idle_dot.setStyleSheet(
            f"background-color: {accent}; border-radius: 4px;"
        )
        if not any(m.id == "clock" for m in self._modules):
            self._idle_label.setText("Edge Island")

    def set_idle_text(self, text: str) -> None:
        """Allow clock/status module to update the idle pill label."""
        if not self._safe_mode_notice:
            self._idle_label.setText(text)

    def set_idle_accessory(self, widget: Optional[QWidget]) -> None:
        """Mount or remove an optional widget in the idle pill."""
        if self._idle_accessory is not None:
            self._idle_layout.removeWidget(self._idle_accessory)
            self._idle_accessory.hide()
            self._idle_accessory.setParent(None)
            self._idle_accessory = None
        if widget is not None:
            widget.setParent(self._idle_widget)
            self._idle_layout.addWidget(widget)
            widget.show()
            self._idle_accessory = widget

    def set_mascot_widget(self, widget: Optional[QWidget]) -> None:
        """Mount or remove the left-side character widget across idle, compact, and expanded states."""
        if self._mascot_widget is not None:
            for lay in (self._idle_layout, self._compact_layout, self._expanded_header):
                lay.removeWidget(self._mascot_widget)
            self._mascot_widget.hide()
            self._mascot_widget.setParent(None)
            self._mascot_widget = None

        self._mascot_widget = widget
        if widget is not None:
            self._mount_mascot_for_state(self._state)
        else:
            self._idle_dot.show()

    def _mount_mascot_for_state(self, state: IslandState) -> None:
        if self._mascot_widget is None:
            self._idle_dot.show()
            return

        self._idle_dot.hide()
        for lay in (self._idle_layout, self._compact_layout, self._expanded_header):
            lay.removeWidget(self._mascot_widget)

        if state == IslandState.IDLE:
            target_lay, target_parent = self._idle_layout, self._idle_widget
        elif state == IslandState.COMPACT:
            target_lay, target_parent = self._compact_layout, self._compact_widget
        elif state == IslandState.EXPANDED:
            target_lay, target_parent = self._expanded_header, self._expanded_widget
        else:
            self._mascot_widget.hide()
            return

        if hasattr(self._mascot_widget, "set_island_state"):
            self._mascot_widget.set_island_state(state.value)
        if self._mascot_widget.parent() is not target_parent:
            self._mascot_widget.setParent(target_parent)
        target_lay.insertWidget(0, self._mascot_widget, 0, Qt.AlignmentFlag.AlignVCenter)
        self._mascot_widget.show()

    def _set_dock_side(self, side: str) -> None:
        self._config.set_value(side, "general", "dock_side")

    def _set_theme(self, theme_name: str) -> None:
        self._config.set_value(theme_name, "general", "theme")
        self._theme.load_theme(theme_name, emit=True)

    def _configure_animator(self) -> None:
        anim = self._config.get("animation", default={})
        self._animator.configure(
            int(anim.get("duration_ms", 260)),
            str(anim.get("easing", "OutBack")),
            float(anim.get("spring_overshoot", 1.15)),
        )

    def _sync_header_icons(self) -> None:
        fg = str(self._theme.data.get("text_primary", "#F4F6FB"))
        accent = str(self._theme.data.get("accent", "#5B8CFF"))
        self._prev_page_btn.setIcon(make_icon("chevron_left", fg, 14))
        self._next_page_btn.setIcon(make_icon("chevron_right", fg, 14))
        self._pin_btn.setIcon(
            make_icon("pin_filled" if self._pinned else "pin", accent if self._pinned else fg, 14)
        )
        self._settings_btn.setIcon(make_icon("settings", fg, 14))

    def _apply_theme(self) -> None:
        self.setStyleSheet(self._theme.build_widget_stylesheet())
        accent = self._theme.data.get("accent", "#5B8CFF")
        self._idle_dot.setStyleSheet(
            f"background-color: {accent}; border-radius: 4px;"
        )
        divider_color = self._theme.color("border", 0.45).name(QColor.NameFormat.HexArgb)
        self._header_divider.setStyleSheet(f"background-color: {divider_color}; border: none;")
        self._sync_header_icons()
        self.update()

    def _on_config_reloaded(self, _event: str, _data: Any) -> None:
        theme_name = str(self._config.get("general", "theme", default="default"))
        if theme_name != self._theme.current_name:
            self._theme.load_theme(theme_name, emit=False)
            self._apply_theme()
        self._configure_animator()

        if self._edge_tucked:
            if not self._edge_hide_enabled():
                self._reveal_from_edge(IslandState.COMPACT if self._activities.current else IslandState.IDLE)
            else:
                rect, radius = self._tucked_geometry(IslandState.IDLE)
                self._animator.snap(rect, radius, opacity=1.0)
                self.setWindowOpacity(1.0)
                if not (self._paused or self._auto_hidden or self._manually_hidden) and not self.isVisible():
                    super().show()
                self._ensure_edge_sensor()
        elif self._state != IslandState.HIDDEN:
            rect, radius = self._target_geometry(self._state)
            self._animator.animate_to(rect, radius, opacity=1.0)
            if self._state == IslandState.IDLE and self._edge_hide_enabled() and not self._pinned:
                self._schedule_edge_hide()
            elif not self._edge_hide_enabled():
                self._edge_hide_timer.stop()
        self.update()

    def _on_theme_reloaded(self, _event: str, _data: Any) -> None:
        self._apply_theme()
