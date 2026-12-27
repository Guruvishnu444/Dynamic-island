"""Frameless, translucent, animated Dynamic Island shell window."""

from __future__ import annotations

import time
from typing import Any, Optional

from PySide6.QtCore import QAbstractAnimation, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainterPath, QPixmap, QScreen
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from edge_island.core.activity_manager import Activity, ActivityManager
from edge_island.core.animator import IslandAnimator
from edge_island.core.config import DEFAULT_CONFIG, ConfigManager
from edge_island.core.event_bus import EventBus
from edge_island.core.island_input import IslandInputMixin
from edge_island.core.island_layout import (
    IslandLayoutMixin,
    IslandState,
    _DisplayWallpaperFilter,
    _FollowSensorStrip,
)
from edge_island.core.island_paging import IslandPagingMixin
from edge_island.core.island_paint import IslandPaintMixin
from edge_island.core.logger import get_logger
from edge_island.core.module_base import IslandModule
from edge_island.core.page_widgets import PaginationDotsBar, SlidingPageStack, _SlideOverlay
from edge_island.core.scroll_physics import PagePositionController
from edge_island.core.theme import THEME_COLORS, ThemeManager
from edge_island.core.winutil import (
    apply_tool_window_style,
    clear_system_backdrop,
    system_reduced_motion,
)
from edge_island.ui.widgets.icons import make_icon

log = get_logger("island_window")


class IslandWindow(IslandInputMixin, IslandPagingMixin, IslandPaintMixin, IslandLayoutMixin, QWidget):
    """Top-level frameless translucent pill/notch window with smooth morphing."""

    _EDGE_GAP = 8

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
        self._paused: bool = False
        self._auto_hidden: bool = False
        self._auto_hide_mode: str = "hide"
        self._manually_hidden: bool = False
        self._edge_tucked: bool = False
        self._panel_target = QPainterPath()
        self._menu_open: bool = False
        self._accepts_input = False
        self._hovered: bool = False
        self._pressed: bool = False
        self._corner_radius: float = float(self._config.get("sizes", "corner_radius", default=24))
        self._page_tints: list[QColor] = []
        self._pill_rect: QRectF = QRectF()
        self._safe_mode_notice: str = ""
        self._edge_line_color = QColor(DEFAULT_CONFIG["edge_line"]["color"])
        self._follow_screen: Optional[QScreen] = None
        self._follow_strips: list[_FollowSensorStrip] = []
        self._cam_active: bool = False
        self._mic_active: bool = False

        self._modules: list[IslandModule] = []
        self._page_modules: list[IslandModule] = []
        self._page_hosts: list[QScrollArea] = []
        self._page_populated: set[int] = set()
        self._drag_start_x: Optional[int] = None
        self._wheel_accum: int = 0
        self._last_scroll_end_mono: float = 0.0
        self._was_at_scroll_end: bool = False
        self._page_motion = PagePositionController()
        self._page_motion_last_tick = time.monotonic()
        self._page_motion_pair: tuple[int, int] | None = None
        self._page_frame_times: list[float] = []
        self._page_motion_timer = QTimer(self)
        self._page_motion_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._page_motion_timer.setInterval(16)
        self._page_motion_timer.timeout.connect(self._advance_page_motion)

        self.setWindowTitle("Edge Island")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint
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
        self._collapse_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._collapse_timer.timeout.connect(self._on_collapse_timeout)

        self._edge_reveal_timer = QTimer(self)
        self._edge_reveal_timer.setSingleShot(True)
        self._edge_reveal_timer.timeout.connect(self._on_edge_reveal_timeout)

        self._edge_exit_timer = QTimer(self)
        self._edge_exit_timer.setInterval(20)
        self._edge_exit_timer.timeout.connect(self._check_edge_exit)

        self._content_snapshot = QPixmap()

        self._last_page_save_timer = QTimer(self)
        self._last_page_save_timer.setSingleShot(True)
        self._last_page_save_timer.setInterval(1200)
        self._last_page_save_timer.timeout.connect(self._persist_last_page)

        self._native_display_filter = _DisplayWallpaperFilter(self._on_display_or_wallpaper_changed)
        qt_app = QApplication.instance()
        self._qt_app_ref = qt_app
        if qt_app is not None:
            qt_app.installNativeEventFilter(self._native_display_filter)
            qt_app.installEventFilter(self)
            self._screen_added_slot = lambda _s: self._on_display_or_wallpaper_changed()
            self._screen_removed_slot = lambda _s: self._on_display_or_wallpaper_changed()
            self._primary_screen_slot = lambda _s: self._on_display_or_wallpaper_changed()
            qt_app.screenAdded.connect(self._screen_added_slot)
            qt_app.screenRemoved.connect(self._screen_removed_slot)
            qt_app.primaryScreenChanged.connect(self._primary_screen_slot)

        self._build_inner_ui()
        self._page_stack.frame_sampled.connect(self._collect_page_frame_sample)
        self._page_stack.page_position_changed.connect(self._dots_bar.set_position)
        self._page_stack.transition_completed.connect(self._log_page_frame_stats)

        self._activities.active_changed.connect(self._on_activity_changed)
        self._bus.subscribe("config_reloaded", self._on_config_reloaded)
        self._bus.subscribe("theme_reloaded", self._on_theme_reloaded)

        self._apply_theme()
        self._configure_animator()
        self._configure_page_transitions()
        self._evaluate_edge_line_color()
        self._snap_tucked_hidden()

    def _build_inner_ui(self) -> None:
        # Size content independently so the edge hit window can shrink to 14 px.
        self._container = QWidget(self)
        self._container.setObjectName("IslandContainer")
        self._container.setMouseTracking(True)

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
        self._expanded_layout = exp_lay = QVBoxLayout(self._expanded_widget)
        exp_lay.setContentsMargins(2, 0, 2, 0)
        exp_lay.setSpacing(4)

        # Expanded header: title and settings
        self._expanded_header_widget = QWidget(self._expanded_widget)
        self._expanded_header = QHBoxLayout(self._expanded_header_widget)
        self._expanded_header.setContentsMargins(2, 0, 2, 0)
        self._expanded_header.setSpacing(8)

        self._page_icon = QLabel(self._expanded_header_widget)
        self._page_icon.setFixedSize(20, 26)
        self._page_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._page_title = QLabel("Edge Island", self._expanded_header_widget)
        self._page_title.setObjectName("IslandTitle")
        title_font = QFont()
        title_font.setWeight(QFont.Weight.DemiBold)
        self._page_title.setFont(title_font)

        self._settings_btn = QPushButton("", self._expanded_header_widget)
        self._settings_btn.setProperty("flatHeader", True)
        self._settings_btn.setFixedSize(26, 26)
        self._settings_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._settings_btn.setAccessibleName("Settings")
        self._settings_btn.setToolTip("Open Edge Island settings")
        self._settings_btn.clicked.connect(self.settings_requested.emit)

        self._expanded_header.addWidget(self._page_icon)
        self._expanded_header.addWidget(self._page_title, 1)
        self._expanded_header.addWidget(self._settings_btn)
        exp_lay.addWidget(self._expanded_header_widget)

        self._page_stack = SlidingPageStack(self._expanded_widget)
        self._page_stack.currentChanged.connect(self._on_page_changed)
        exp_lay.addWidget(self._page_stack, 1)

        self._dots_bar = PaginationDotsBar(self._expanded_widget)
        self._dots_bar.page_clicked.connect(self._on_dot_clicked)
        exp_lay.addWidget(self._dots_bar)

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

    @property
    def state(self) -> IslandState:
        return self._state

    def show(self) -> None:
        if self._paused or self._manually_hidden or (self._auto_hidden and self._state == IslandState.HIDDEN):
            return
        self._sync_follow_strips()
        super().show()

    def _hide_inner_contents(self) -> None:
        self._container.hide()
        self._idle_widget.hide()
        self._compact_widget.hide()
        self._expanded_widget.hide()

    def _suspend_hidden_rendering(self) -> None:
        """Stop presentation-only animation work while the island is hidden."""
        self._cancel_page_motion()
        self._content_snapshot = QPixmap()
        self._animator.stop()
        self._hover_timer.stop()
        self._collapse_timer.stop()
        self._edge_exit_timer.stop()
        for animation in self.findChildren(QAbstractAnimation):
            if animation.state() == QAbstractAnimation.State.Running and animation.totalDuration() > 0:
                animation.setCurrentTime(animation.totalDuration())
            animation.stop()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        """Release application filters, signal hooks, and window-owned timers."""
        self._suspend_hidden_rendering()
        if self._last_page_save_timer.isActive():
            self._last_page_save_timer.stop()
            self._persist_last_page()
        self._hover_timer.stop()
        self._collapse_timer.stop()
        self._edge_reveal_timer.stop()
        self._clear_follow_strips()
        qt_app = self._qt_app_ref
        if qt_app is not None:
            qt_app.removeNativeEventFilter(self._native_display_filter)
            qt_app.removeEventFilter(self)
            for signal, slot in (
                (qt_app.screenAdded, self._screen_added_slot),
                (qt_app.screenRemoved, self._screen_removed_slot),
                (qt_app.primaryScreenChanged, self._primary_screen_slot),
            ):
                try:
                    signal.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass
        self._bus.unsubscribe("config_reloaded", self._on_config_reloaded)
        self._bus.unsubscribe("theme_reloaded", self._on_theme_reloaded)
        try:
            self._activities.active_changed.disconnect(self._on_activity_changed)
        except (RuntimeError, TypeError):
            pass
        for timer in self.findChildren(QTimer):
            timer.stop()
        super().closeEvent(event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._accepts_input = False
        apply_tool_window_style(int(self.winId()), no_activate=True)
        clear_system_backdrop(int(self.winId()))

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
        if self._modules == modules and self._page_hosts:
            return
        self._modules = modules
        self.rebuild_pages()
        self._refresh_idle_summary()

    def pop_open(self) -> None:
        """Open for keyboard input when another launch activates this instance."""
        self._auto_hidden = False
        self._manually_hidden = False
        if self._paused:
            self.set_paused(False)
        self._collapse_timer.stop()
        self.set_state(IslandState.EXPANDED)
        self.raise_()
        self.activate_for_input()
        self.setFocus()

    def _expand_current_activity(self) -> None:
        activity = self._activities.current
        if self._state == IslandState.COMPACT and activity:
            self.show_module_page(activity.source)
        else:
            self.set_state(IslandState.EXPANDED)

    def toggle_visible(self) -> None:
        if self._state == IslandState.HIDDEN or not self.isVisible() or self._edge_tucked:
            self._auto_hidden = False
            self._manually_hidden = False
            if self._edge_tucked:
                target = IslandState.COMPACT if self._activities.current else IslandState.EXPANDED
                self._reveal_from_edge(target)
            else:
                if self._activities.current:
                    self.set_state(IslandState.COMPACT)
                else:
                    self._snap_tucked_hidden()
        else:
            self._manually_hidden = True
            self._edge_tucked = False
            self._edge_reveal_timer.stop()
            self._clear_follow_strips()
            self.set_state(IslandState.HIDDEN)

    def set_auto_hidden(self, hidden: bool, mode: Optional[str] = None) -> None:
        """Hide the island for fullscreen, optionally leaving its edge blade visible."""
        mode = str(
            mode or self._config.get("behavior", "auto_hide_mode", default="hide")
        ).lower()
        if mode not in ("hide", "minimal"):
            mode = "hide"
        if hidden == self._auto_hidden and (not hidden or mode == self._auto_hide_mode):
            return
        self._auto_hidden = hidden
        self._auto_hide_mode = mode if hidden else "hide"
        self._bus.emit("fullscreen_hidden", hidden)
        if hidden:
            self._hover_timer.stop()
            self._collapse_timer.stop()
            self._edge_reveal_timer.stop()
            self._clear_follow_strips()
            if mode == "minimal" and not self._paused and not self._manually_hidden:
                self._suspend_hidden_rendering()
                self._edge_tucked = True
                self._state = IslandState.IDLE
                self._hovered = False
                self._pressed = False
                self._hide_inner_contents()
                self._accepts_input = False
                apply_tool_window_style(int(self.winId()), no_activate=True)
                self._bus.emit("island_edge_tucked", True)
                self._bus.emit("island_state_changed", IslandState.IDLE.value)
                rect, radius = self._tucked_geometry(IslandState.IDLE)
                self._animator.snap(rect, radius, opacity=1.0)
                self._apply_tucked_hit_window(rect)
                self.setWindowOpacity(1.0)
                super().show()
                self.update()
            else:
                self._edge_tucked = False
                self.set_state(IslandState.HIDDEN)
        else:
            if self._paused or self._manually_hidden:
                return
            if self._activities.current:
                self._reveal_from_edge(IslandState.COMPACT)
            else:
                self._snap_tucked_hidden()

    def set_paused(self, paused: bool) -> None:
        self._paused = paused
        self.pause_toggled.emit(paused)
        self._bus.emit("island_paused", paused)
        if paused:
            self._edge_tucked = False
            self._edge_reveal_timer.stop()
            self._clear_follow_strips()
            self.set_state(IslandState.HIDDEN)
        else:
            self._manually_hidden = False
            if self._activities.current:
                self._reveal_from_edge(IslandState.COMPACT)
            else:
                self._snap_tucked_hidden()

    def set_state(self, new_state: IslandState) -> None:
        if (
            new_state == self._state
            and not self._edge_tucked
            and self.isVisible() != (new_state == IslandState.HIDDEN)
        ):
            return

        if new_state == IslandState.HIDDEN:
            self._state = new_state
            self._suspend_hidden_rendering()
            self._bus.emit("island_state_changed", new_state.value)
            self._edge_reveal_timer.stop()
            self._clear_follow_strips()
            self._animator.stop()
            self.hide()
            return

        self._content_snapshot = QPixmap()
        self._edge_tucked = False
        self._edge_reveal_timer.stop()

        collapsing = self._state == IslandState.EXPANDED and new_state == IslandState.COMPACT
        self._state = new_state
        self._bus.emit("island_edge_tucked", False)
        self._bus.emit("island_state_changed", new_state.value)
        self._clear_follow_strips()

        if not self.isVisible():
            super().show()

        if new_state != IslandState.EXPANDED:
            self._cancel_page_motion()
        self._sync_content_visibility(new_state)
        self._resize_shell(new_state, collapsing=collapsing)
        if new_state == IslandState.COMPACT:
            self._edge_exit_timer.stop()
        elif self._hovered:
            self._watch_for_exit()
        if new_state == IslandState.COMPACT and self._hovered:
            self._schedule_hover_expand()

    def _sync_content_visibility(self, state: IslandState) -> None:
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

    def _resize_shell(self, state: IslandState, *, collapsing: bool = False) -> None:
        rect, radius = self._target_geometry(state)
        side = self._config.get("general", "dock_side", default="top")
        self._panel_target = self._build_shell_path(rect, radius, side, self._is_notch())
        if state == IslandState.EXPANDED:
            height = rect.height()
            if height < 220:
                spacing, margins = 4, (14, 8, 14, 4)
            elif height < 254:
                spacing, margins = 4, (16, 6, 16, 4)
            else:
                spacing, margins = 8, (16, 12, 16, 8)
            self._dots_bar.setFixedHeight(18 if height < 220 else PaginationDotsBar.CELL_SIZE)
            self._expanded_layout.setSpacing(spacing)
            self._body_layout.setContentsMargins(*margins)
        # Lay out once at the final size. Reflowing every intermediate width
        # causes text to wrap and controls to jump during the spring.
        self._container.resize(rect.size().toSize())
        self._body_layout.activate()
        self._animate_shell(rect, radius, collapsing=collapsing)
        if self._animator.is_running and self._content_fraction() < 0.99:
            self._container.hide()

    def _animate_shell(self, rect: QRectF, radius: float, *, collapsing: bool) -> None:
        if self._reduce_motion():
            self._animator.snap(rect, radius)
        elif collapsing:
            self._animator.animate_to(rect, radius, duration_ms=90)
        else:
            self._animator.animate_to(rect, radius)

    def refresh_compact_width(self) -> None:
        """Animate to the current compact width hint when its content changes."""
        if self._state != IslandState.COMPACT:
            return
        self._resize_shell(self._state)

    def _on_display_or_wallpaper_changed(self) -> None:
        self._evaluate_edge_line_color()
        if self._edge_tucked and not self._animator.is_running:
            bar_rect, bar_radius = self._tucked_geometry(IslandState.IDLE)
            self._animator.snap(bar_rect, bar_radius, opacity=1.0)
            self._apply_tucked_hit_window(bar_rect)
            self._sync_follow_strips()
        self.update()

    def _tuck_to_edge(self) -> None:
        if self._edge_tucked:
            return
        self._edge_exit_timer.stop()
        self._cancel_page_motion()
        if self._container.isVisible() and not self._reduce_motion():
            self._content_snapshot = self._container.grab()
        self._edge_tucked = True
        self._state = IslandState.IDLE
        self._bus.emit("island_edge_tucked", True)
        self._bus.emit("island_state_changed", IslandState.IDLE.value)
        self._hovered = False
        self._pressed = False
        self._hover_timer.stop()
        self._collapse_timer.stop()
        self._hide_inner_contents()
        rect, radius = self._tucked_geometry(IslandState.IDLE)
        self._animate_shell(rect, radius, collapsing=True)
        if not self._animator.is_running:
            self._on_anim_finished()

    def _snap_tucked_hidden(self) -> None:
        self._content_snapshot = QPixmap()
        self._edge_reveal_timer.stop()
        self._edge_exit_timer.stop()
        self._edge_tucked = True
        self._state = IslandState.IDLE
        self._hovered = False
        self._pressed = False
        self._hide_inner_contents()
        rect, radius = self._tucked_geometry(IslandState.IDLE)
        self._animator.snap(rect, radius, opacity=1.0)
        self._apply_tucked_hit_window(rect)
        self.setWindowOpacity(1.0)
        if not (self._paused or self._auto_hidden or self._manually_hidden):
            super().show()
            self._sync_follow_strips()

    def _reveal_from_edge(self, target: IslandState) -> None:
        if self._paused or self._auto_hidden or self._manually_hidden:
            return
        self.set_state(target)

    def _on_anim_frame(self, pill_rect: QRectF, radius: float, opacity: float) -> None:
        self._corner_radius = radius
        win_x = int(round(pill_rect.x()))
        win_y = int(round(pill_rect.y()))
        win_w = max(2, int(round(pill_rect.width())))
        win_h = max(2, int(round(pill_rect.height())))
        self.setGeometry(win_x, win_y, win_w, win_h)
        self._pill_rect = QRectF(0, 0, win_w, win_h)
        if not self._edge_tucked:
            self._container.move(
                (win_w - self._container.width()) // 2,
                (win_h - self._container.height()) // 2,
            )
            if self._content_fraction() >= 0.99 or not self._animator.is_running:
                self._content_snapshot = QPixmap()
                self._container.show()
            elif self._content_snapshot.isNull():
                self._content_snapshot = self._container.grab()
                self._container.hide()
        if abs(self.windowOpacity() - opacity) > 0.004:
            self.setWindowOpacity(opacity)
        self.update()

    def _content_fraction(self) -> float:
        return min(
            self._pill_rect.width() / max(1, self._container.width()),
            self._pill_rect.height() / max(1, self._container.height()),
        )

    def _on_anim_finished(self) -> None:
        self._content_snapshot = QPixmap()
        if self._edge_tucked:
            bar_rect, _ = self._tucked_geometry(IslandState.IDLE)
            self._apply_tucked_hit_window(bar_rect)
            self._sync_follow_strips()
        self.update()

    def _on_activity_changed(self, activity: Optional[Activity]) -> None:
        # A timer tick can reuse the mounted view.
        if activity and self._compact_active_child is not None and activity.compact_widget is self._compact_active_child:
            return
        # Clear old compact child
        if self._compact_active_child is not None:
            self._compact_layout.removeWidget(self._compact_active_child)
            self._compact_active_child.hide()
            self._compact_active_child = None

        if activity is None:
            self._compact_fallback.setText("")
            self._compact_fallback.show()
            if self._state == IslandState.COMPACT:
                self._tuck_to_edge()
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

        if (
            not self._paused
            and not self._auto_hidden
            and not self._manually_hidden
            and (self._state == IslandState.IDLE or self._edge_tucked)
        ):
            self.set_state(IslandState.COMPACT)
        else:
            self.refresh_compact_width()
        self.update()

    def _refresh_idle_summary(self) -> None:
        if self._safe_mode_notice:
            return
        neutral = self._theme.data.get("text_secondary", THEME_COLORS["text_secondary"])
        self._idle_dot.setStyleSheet(
            f"background-color: {neutral}; border-radius: 4px;"
        )
        self._idle_label.setText("Edge Island")

    def set_idle_text(self, text: str) -> None:
        """Update the idle pill label for modules and plugins."""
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
        self._animator.configure_spring(
            preset=str(anim.get("preset", "Snappy")),
            speed=float(anim.get("speed", 1.0)),
            stiffness=float(anim.get("stiffness", 340.0)),
            damping=float(anim.get("damping", 28.0)),
        )

    def _reduce_motion(self) -> bool:
        preference = self._config.get("animation", "reduce_motion", default="auto")
        return preference == "on" or (preference == "auto" and system_reduced_motion())

    def _apply_theme(self) -> None:
        self.setStyleSheet(self._theme.build_widget_stylesheet())
        for idx in self._page_populated:
            self._page_hosts[idx].setStyleSheet(self._theme.build_widget_stylesheet(self._page_modules[idx].id))
        self._refresh_page_colors()
        self._sync_page_icon()
        neutral = self._theme.data.get("text_secondary", THEME_COLORS["text_secondary"])
        self._idle_dot.setStyleSheet(
            f"background-color: {neutral}; border-radius: 4px;"
        )
        self._settings_btn.setIcon(make_icon("settings", self._theme.color("text_secondary"), 17))
        self.update()

    def _on_config_reloaded(self, _event: str, _data: Any) -> None:
        self._cancel_page_motion()
        theme_name = str(self._config.get("general", "theme", default="default"))
        if theme_name != self._theme.current_name:
            self._theme.load_theme(theme_name, emit=False)
            self._apply_theme()
        self._configure_animator()
        self._configure_page_transitions()
        self._evaluate_edge_line_color()

        if self._edge_tucked:
            rect, radius = self._tucked_geometry(IslandState.IDLE)
            self._animator.snap(rect, radius, opacity=1.0)
            self._apply_tucked_hit_window(rect)
            self.setWindowOpacity(1.0)
            if not (self._paused or self._auto_hidden or self._manually_hidden) and not self.isVisible():
                super().show()
            self._sync_follow_strips()
        elif self._state != IslandState.HIDDEN:
            self._resize_shell(self._state)
        self.update()

    def _on_theme_reloaded(self, _event: str, _data: Any) -> None:
        self._evaluate_edge_line_color()
        self._apply_theme()
