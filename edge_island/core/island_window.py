"""Frameless, translucent, animated Dynamic Island shell window."""

from __future__ import annotations

from enum import Enum
import math
import time
from typing import Any, Optional

from PySide6.QtCore import (
    QAbstractNativeEventFilter,
    QEasingCurve,
    QEvent,
    QPoint,
    QPropertyAnimation,
    QRect,
    QRectF,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QCursor,
    QDragEnterEvent,
    QDropEvent,
    QFont,
    QGuiApplication,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QPixmap,
    QScreen,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QAbstractScrollArea,
    QApplication,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from edge_island.core.activity_manager import Activity, ActivityManager
from edge_island.core.animator import IslandAnimator, refresh_interval_ms
from edge_island.core.config import ConfigManager
from edge_island.core.event_bus import EventBus
from edge_island.core.frame_stats import summarize_frame_intervals
from edge_island.core.logger import get_logger
from edge_island.core.module_base import IslandModule
from edge_island.core.scroll_physics import PagePositionController
from edge_island.core.theme import ThemeManager
from edge_island.core.winutil import apply_tool_window_style, system_reduced_motion
from edge_island.ui.widgets.icons import make_icon

log = get_logger("island_window")

_WM_SETTINGCHANGE = 0x001A
_WM_DISPLAYCHANGE = 0x007E


class _DisplayWallpaperFilter(QAbstractNativeEventFilter):
    """Listen for Windows display or wallpaper changes to refresh auto edge-line contrast."""

    def __init__(self, on_change) -> None:
        super().__init__()
        self._on_change = on_change

    def nativeEventFilter(self, event_type, message):  # type: ignore[override]
        if event_type == b"windows_generic_MSG" and message is not None:
            try:
                import ctypes
                from ctypes import wintypes

                class MSG(ctypes.Structure):
                    _fields_ = [
                        ("hwnd", wintypes.HWND),
                        ("message", wintypes.UINT),
                        ("wParam", wintypes.WPARAM),
                        ("lParam", wintypes.LPARAM),
                        ("time", wintypes.DWORD),
                        ("pt", wintypes.POINT),
                    ]

                msg = MSG.from_address(int(message))
                if msg.message in (_WM_DISPLAYCHANGE, _WM_SETTINGCHANGE):
                    QTimer.singleShot(150, self._on_change)
            except Exception:
                pass
        return False, 0


class _FollowSensorStrip(QWidget):
    """Tiny invisible edge-flush hit strip used on secondary monitors in follow_mouse mode."""

    hovered = Signal(object)  # QScreen

    def __init__(self, screen: QScreen, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._screen = screen
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setMouseTracking(True)
        self.setAcceptDrops(True)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        apply_tool_window_style(int(self.winId()), no_activate=True)

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        self.hovered.emit(self._screen)

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 1))


class PaginationDotsBar(QWidget):
    """Bottom clickable pagination dots indicator."""

    page_clicked = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._count = 1
        self._current = 0
        self._active_color = QColor("#FFFFFF")
        self._inactive_color = QColor("#9A9A9A")
        self.setFixedHeight(14)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_pages(self, count: int, current: int) -> None:
        self._count = max(1, count)
        self._current = max(0, min(current, self._count - 1))
        self.update()

    def set_colors(self, active: QColor, inactive: QColor) -> None:
        self._active_color = active
        self._inactive_color = inactive
        self.update()

    def _dot_rects(self) -> list[QRectF]:
        step = 13.0
        total_w = (self._count - 1) * step
        cx0 = (self.width() - total_w) / 2.0
        cy = self.height() / 2.0
        rects: list[QRectF] = []
        for i in range(self._count):
            cx = cx0 + i * step
            rects.append(QRectF(cx - 5.5, cy - 6.0, 11.0, 12.0))
        return rects

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            for idx, r in enumerate(self._dot_rects()):
                if r.contains(pos):
                    self.page_clicked.emit(idx)
                    event.accept()
                    return
        super().mousePressEvent(event)

    def paintEvent(self, _event: QPaintEvent) -> None:
        if self._count <= 1:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        step = 13.0
        total_w = (self._count - 1) * step
        cx0 = (self.width() - total_w) / 2.0
        cy = self.height() / 2.0
        for i in range(self._count):
            cx = cx0 + i * step
            active = (i == self._current)
            rad = 3.2 if active else 2.2
            c = QColor(self._active_color if active else self._inactive_color)
            if not active:
                c.setAlphaF(0.45)
            painter.setBrush(c)
            painter.drawEllipse(QRectF(cx - rad, cy - rad, rad * 2.0, rad * 2.0))


class _SlideOverlay(QWidget):
    """Lightweight temporary painter overlay for crisp horizontal page slides."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._old_pix = QPixmap()
        self._new_pix = QPixmap()
        self._direction = 1
        self._progress = 0.0
        self._mode = "slide_fade"
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.hide()

    def start(self, old_pix: QPixmap, new_pix: QPixmap, direction: int) -> None:
        self._old_pix = old_pix
        self._new_pix = new_pix
        self._direction = 1 if direction >= 0 else -1
        self._progress = 0.0
        self.setGeometry(self.parentWidget().rect())
        self.raise_()
        self.show()

    def set_progress(self, t: float) -> None:
        self._progress = max(0.0, min(1.0, t))
        self.update()

    def set_mode(self, mode: str) -> None:
        self._mode = mode
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        w = self.width()
        if w <= 0:
            return
        p = QPainter(self)
        if self._mode == "fade":
            if not self._old_pix.isNull():
                p.setOpacity(1.0 - self._progress)
                p.drawPixmap(0, 0, self._old_pix)
            if not self._new_pix.isNull():
                p.setOpacity(self._progress)
                p.drawPixmap(0, 0, self._new_pix)
            return

        shift = self._progress * float(w)
        old_x = int(round(-self._direction * shift))
        new_x = int(round(self._direction * (float(w) - shift)))
        if not self._old_pix.isNull():
            p.setOpacity(1.0 - self._progress if self._mode == "slide_fade" else 1.0)
            p.drawPixmap(old_x, 0, self._old_pix)
        if not self._new_pix.isNull():
            p.setOpacity(self._progress if self._mode == "slide_fade" else 1.0)
            p.drawPixmap(new_x, 0, self._new_pix)


class SlidingPageStack(QStackedWidget):
    """QStackedWidget supporting horizontal slide transitions."""

    frame_sampled = Signal(float)
    transition_completed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._overlay = _SlideOverlay(self)
        self._last_frame_at: float | None = None
        self._slide_anim = QVariantAnimation(self)
        self._slide_anim.setDuration(180)
        self._slide_anim.setStartValue(0.0)
        self._slide_anim.setEndValue(1.0)
        self._slide_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._slide_anim.valueChanged.connect(self._on_animation_frame)
        self._slide_anim.finished.connect(self._on_animation_finished)
        self._mode = "slide_fade"
        self._motion_pair: tuple[int, int] | None = None

    def configure_transition(self, mode: str, duration_ms: int) -> None:
        self._mode = mode if mode in ("slide_fade", "slide", "fade", "none") else "slide_fade"
        self._slide_anim.setDuration(max(1, int(duration_ms)))
        if self._mode == "none":
            self._slide_anim.stop()
            self._overlay.hide()
            self._motion_pair = None

    def _on_animation_frame(self, value) -> None:
        now = time.monotonic()
        if self._last_frame_at is not None:
            self.frame_sampled.emit((now - self._last_frame_at) * 1000.0)
        self._last_frame_at = now
        self._overlay.set_progress(float(value))

    def _on_animation_finished(self) -> None:
        self._last_frame_at = None
        self._overlay.hide()
        self.transition_completed.emit()

    def slide_to(self, target_idx: int, direction: int = 1) -> None:
        cur_idx = self.currentIndex()
        if target_idx == cur_idx or target_idx < 0 or target_idx >= self.count():
            return
        if self._mode == "none" or self.width() <= 10 or not self.isVisible():
            self._slide_anim.stop()
            self._overlay.hide()
            self.setCurrentIndex(target_idx)
            return
        old_w = self.currentWidget()
        new_w = self.widget(target_idx)
        old_pix = old_w.grab() if old_w is not None else QPixmap()
        self.setCurrentIndex(target_idx)
        if new_w is not None:
            new_w.resize(self.size())
        new_pix = new_w.grab() if new_w is not None else QPixmap()
        if old_pix.isNull() or new_pix.isNull():
            return
        self._slide_anim.stop()
        self._overlay.start(old_pix, new_pix, direction)
        self._overlay.set_mode(self._mode)
        self._last_frame_at = time.monotonic()
        self._slide_anim.start()

    def set_motion_frame(
        self,
        old_idx: int,
        new_idx: int,
        old_pix: QPixmap,
        new_pix: QPixmap,
        progress: float,
        direction: int,
        mode: str,
    ) -> None:
        pair = (old_idx, new_idx)
        if mode == "none":
            self._overlay.hide()
            self._motion_pair = pair
            return
        if pair != self._motion_pair:
            self._slide_anim.stop()
            self._overlay.start(old_pix, new_pix, direction)
            self._motion_pair = pair
        self._overlay._direction = 1 if direction >= 0 else -1
        self._overlay.set_mode(mode)
        self._overlay.set_progress(progress)

    def finish_motion(self, target_idx: int) -> None:
        self._slide_anim.stop()
        self.setCurrentIndex(target_idx)
        self._motion_pair = None
        self._overlay.hide()

    def clear_motion_frame(self) -> None:
        self._motion_pair = None
        self._overlay.hide()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._overlay.isVisible():
            self._overlay.setGeometry(self.rect())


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
        self._auto_hide_mode: str = "hide"
        self._manually_hidden: bool = False
        self._edge_tucked: bool = False
        self._menu_open: bool = False
        self._hovered: bool = False
        self._pressed: bool = False
        self._corner_radius: float = float(self._config.get("sizes", "corner_radius", default=18))
        self._pill_rect: QRectF = QRectF()
        self._safe_mode_notice: str = ""
        self._edge_line_color: QColor = QColor("#FFFFFF")
        self._follow_screen: Optional[QScreen] = None
        self._follow_strips: list[_FollowSensorStrip] = []
        self._cam_active: bool = False
        self._mic_active: bool = False

        self._modules: list[IslandModule] = []
        self._page_modules: list[IslandModule] = []
        self._page_hosts: list[QWidget] = []
        self._page_populated: set[int] = set()
        self._drag_start_x: Optional[int] = None
        self._drag_moved: bool = False
        self._pin_grace_until: float = 0.0
        self._wheel_accum: int = 0
        self._last_scroll_end_mono: float = 0.0
        self._was_at_scroll_end: bool = False
        self._page_motion = PagePositionController()
        self._page_motion_last_tick = time.monotonic()
        self._page_motion_pair: tuple[int, int] | None = None
        self._page_motion_direction = 1
        self._page_frame_times: list[float] = []
        self._page_motion_timer = QTimer(self)
        self._page_motion_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._page_motion_timer.setInterval(16)
        self._page_motion_timer.timeout.connect(self._advance_page_motion)

        self._glow_started_mono = time.monotonic()
        self._active_glow_timer = QTimer(self)
        self._active_glow_timer.setInterval(50)
        self._active_glow_timer.timeout.connect(self.update)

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

        self._page_toast_timer = QTimer(self)
        self._page_toast_timer.setSingleShot(True)
        self._page_toast_timer.setInterval(700)
        self._page_toast_timer.timeout.connect(lambda: self._page_toast_lbl.hide())

        self._last_page_save_timer = QTimer(self)
        self._last_page_save_timer.setSingleShot(True)
        self._last_page_save_timer.setInterval(1200)
        self._last_page_save_timer.timeout.connect(self._persist_last_page)

        self._native_display_filter = _DisplayWallpaperFilter(self._on_display_or_wallpaper_changed)
        qt_app = QApplication.instance()
        if qt_app is not None:
            qt_app.installNativeEventFilter(self._native_display_filter)
            qt_app.installEventFilter(self)
            qt_app.screenAdded.connect(lambda _s: self._on_display_or_wallpaper_changed())
            qt_app.screenRemoved.connect(lambda _s: self._on_display_or_wallpaper_changed())
            qt_app.primaryScreenChanged.connect(lambda _s: self._on_display_or_wallpaper_changed())

        self._build_inner_ui()
        self._page_stack.frame_sampled.connect(self._collect_page_frame_sample)
        self._page_stack.transition_completed.connect(self._log_page_frame_stats)

        self._activities.active_changed.connect(self._on_activity_changed)
        self._bus.subscribe("config_reloaded", self._on_config_reloaded)
        self._bus.subscribe("theme_reloaded", self._on_theme_reloaded)

        self._apply_theme()
        self._configure_animator()
        self._system_reduced_motion_cache = None
        self._configure_page_transitions()
        self._evaluate_edge_line_color()
        self._snap_tucked_hidden()

    def _build_inner_ui(self) -> None:
        self._outer_layout = QVBoxLayout(self)
        self._outer_layout.setContentsMargins(0, 0, 0, 0)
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

        # Expanded header: title + pin/settings
        self._expanded_header_widget = QWidget(self._expanded_widget)
        self._expanded_header = QHBoxLayout(self._expanded_header_widget)
        self._expanded_header.setContentsMargins(2, 0, 2, 0)
        self._expanded_header.setSpacing(6)

        self._page_title = QLabel("Edge Island", self._expanded_header_widget)
        title_font = QFont()
        title_font.setWeight(QFont.Weight.DemiBold)
        self._page_title.setFont(title_font)

        self._pin_btn = QPushButton("", self._expanded_header_widget)
        self._pin_btn.setProperty("flatHeader", True)
        self._pin_btn.setFixedSize(26, 26)
        self._pin_btn.setToolTip("Pin open")
        self._pin_btn.clicked.connect(self.toggle_pin)

        self._settings_btn = QPushButton("", self._expanded_header_widget)
        self._settings_btn.setProperty("flatHeader", True)
        self._settings_btn.setFixedSize(26, 26)
        self._settings_btn.setToolTip("Open Edge Island settings")
        self._settings_btn.clicked.connect(self.settings_requested.emit)

        self._expanded_header.addWidget(self._page_title, 1)
        self._expanded_header.addWidget(self._pin_btn)
        self._expanded_header.addWidget(self._settings_btn)
        exp_lay.addWidget(self._expanded_header_widget)

        self._page_stack = SlidingPageStack(self._expanded_widget)
        self._page_stack.currentChanged.connect(self._on_page_changed)
        exp_lay.addWidget(self._page_stack, 1)

        # Bottom pagination footer: temporary ~700 ms page name + clickable dots
        self._footer_widget = QWidget(self._expanded_widget)
        footer_lay = QHBoxLayout(self._footer_widget)
        footer_lay.setContentsMargins(2, 0, 2, 0)
        footer_lay.setSpacing(6)

        self._page_toast_lbl = QLabel("", self._footer_widget)
        self._page_toast_lbl.setProperty("muted", True)
        self._page_toast_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._page_toast_lbl.hide()

        self._dots_bar = PaginationDotsBar(self._footer_widget)
        self._dots_bar.page_clicked.connect(self._on_dot_clicked)

        footer_lay.addWidget(self._page_toast_lbl, 0)
        footer_lay.addWidget(self._dots_bar, 1)
        exp_lay.addWidget(self._footer_widget)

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
        self._sync_follow_strips()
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
        self._page_motion_timer.stop()
        self._page_stack.finish_motion(max(0, self._page_stack.currentIndex()))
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
            self._dots_bar.set_pages(1, 0)
            self._dots_bar.hide()
            self._page_motion.set_pages(1, 0)
        else:
            target_idx = 0
            lookup_id = current_mod_id
            if not lookup_id and bool(self._config.get("behavior", "remember_last_page", default=True)):
                lookup_id = str(self._config.get("behavior", "last_page_id", default="")) or None
            if lookup_id:
                for i, m in enumerate(self._page_modules):
                    if m.id == lookup_id:
                        target_idx = i
                        break
            self._dots_bar.setVisible(len(self._page_modules) > 1)
            self._page_stack.setCurrentIndex(target_idx)
            self._page_motion.set_pages(len(self._page_modules), target_idx)
            self._on_page_changed(target_idx)
        self._page_motion_pair = None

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

    def _on_dot_clicked(self, idx: int) -> None:
        cur = self._page_stack.currentIndex()
        if idx == cur or not (0 <= idx < len(self._page_modules)):
            return
        self._cancel_page_motion()
        direction = 1 if idx > cur else -1
        self._ensure_page_populated(idx)
        self._page_stack.slide_to(idx, direction)
        self._show_page_toast(self._page_modules[idx].name)
        self._bus.emit("island_interacted", "page_dot")

    def step_page(self, delta: int) -> None:
        count = len(self._page_modules)
        if count <= 1 or delta == 0:
            return
        self._cancel_page_motion()
        cur = self._page_stack.currentIndex()
        wrap = bool(self._config.get("behavior", "scroll_wrap", default=True))
        if wrap:
            nxt = (cur + delta) % count
        else:
            nxt = max(0, min(count - 1, cur + delta))
            if nxt == cur:
                return
        direction = 1 if delta > 0 else -1
        self._ensure_page_populated(nxt)
        self._page_stack.slide_to(nxt, direction)
        self._show_page_toast(self._page_modules[nxt].name)
        self._bus.emit("island_interacted", "page_step")

    def show_module_page(self, module_id: str) -> None:
        """Switch expanded view to a specific module ID and expand."""
        self._cancel_page_motion()
        for i, m in enumerate(self._page_modules):
            if m.id == module_id:
                self._ensure_page_populated(i)
                cur = self._page_stack.currentIndex()
                if i != cur:
                    self._page_stack.slide_to(i, 1 if i > cur else -1)
                    self._show_page_toast(m.name)
                break
        self.set_state(IslandState.EXPANDED)

    def _show_page_toast(self, name: str) -> None:
        self._page_toast_lbl.setText(name)
        self._page_toast_lbl.show()
        self._page_toast_timer.start()

    def _persist_last_page(self) -> None:
        if not bool(self._config.get("behavior", "remember_last_page", default=True)):
            return
        idx = self._page_stack.currentIndex()
        if 0 <= idx < len(self._page_modules):
            mod_id = self._page_modules[idx].id
            if mod_id != self._config.get("behavior", "last_page_id", default=""):
                self._config.set_value(mod_id, "behavior", "last_page_id", save=True, emit=False)

    def pop_open(self, pin: bool = True) -> None:
        """Pop the island open to Expanded view (used by IPC/hotkeys)."""
        self._auto_hidden = False
        self._manually_hidden = False
        if self._paused:
            self.set_paused(False)
        self._edge_hide_timer.stop()
        self._collapse_timer.stop()
        if pin:
            self._pinned = True
            self._pin_grace_until = time.monotonic() + 0.35
        self._sync_header_icons()
        self._pin_btn.setToolTip("Unpin" if self._pinned else "Pin open")
        apply_tool_window_style(int(self.winId()), no_activate=not self._pinned)
        self.set_state(IslandState.EXPANDED)
        if self._pinned:
            self.raise_()
            self.activateWindow()
            self.setFocus()

    def toggle_pin(self) -> None:
        self._pinned = not self._pinned
        self._sync_header_icons()
        self._pin_btn.setToolTip("Unpin" if self._pinned else "Pin open")
        apply_tool_window_style(int(self.winId()), no_activate=not self._pinned)
        if self._pinned:
            self._pin_grace_until = time.monotonic() + 0.35
            self._edge_hide_timer.stop()
            self._collapse_timer.stop()
            self.set_state(IslandState.EXPANDED)
            self.raise_()
            self.activateWindow()
            self.setFocus()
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
            self._edge_hide_timer.stop()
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
            self._pinned = False
            self._hover_timer.stop()
            self._collapse_timer.stop()
            self._edge_hide_timer.stop()
            self._edge_reveal_timer.stop()
            self._clear_follow_strips()
            if mode == "minimal" and not self._paused and not self._manually_hidden:
                self._edge_tucked = True
                self._state = IslandState.IDLE
                self._hovered = False
                self._pressed = False
                self._hide_inner_contents()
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
            self._pinned = False
            self._edge_tucked = False
            self._edge_hide_timer.stop()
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
            self._sync_active_glow_timer()
            self._bus.emit("island_state_changed", new_state.value)
            self._edge_hide_timer.stop()
            self._edge_reveal_timer.stop()
            self._clear_follow_strips()
            self._animator.stop()
            self.hide()
            return

        was_tucked = self._edge_tucked
        self._edge_tucked = False
        self._edge_reveal_timer.stop()
        if new_state != IslandState.IDLE:
            self._edge_hide_timer.stop()

        self._state = new_state
        self._sync_active_glow_timer()
        self._bus.emit("island_edge_tucked", False)
        self._bus.emit("island_state_changed", new_state.value)
        self._clear_follow_strips()

        if was_tucked:
            tuck_rect, tuck_radius = self._tucked_geometry(new_state)
            self._animator.snap(tuck_rect, tuck_radius, opacity=1.0)
            self.setWindowOpacity(1.0)

        if not self.isVisible():
            super().show()

        self._sync_content_visibility(new_state, fade=True)
        rect, radius = self._target_geometry(new_state)
        self._animator.animate_to(rect, radius, opacity=1.0)

        if new_state == IslandState.IDLE and not self._pinned:
            self._tuck_to_edge()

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

    def refresh_compact_width(self) -> None:
        """Animate to the current compact width hint when its content changes."""
        if self._state != IslandState.COMPACT or self._compact_active_child is None:
            return
        rect, radius = self._target_geometry(self._state)
        self._animator.animate_to(rect, radius, opacity=1.0)

    def _target_screen(self) -> Optional[QScreen]:
        screens = QApplication.screens()
        if not screens:
            return None
        mon = self._config.get("general", "monitor", default="primary")
        if str(mon).lower() == "follow_mouse":
            if self._follow_screen in screens:
                return self._follow_screen
            cur = QGuiApplication.screenAt(QCursor.pos())
            if cur in screens:
                self._follow_screen = cur
                return cur
        elif isinstance(mon, int) or (isinstance(mon, str) and mon.isdigit()):
            idx = int(mon)
            if 0 <= idx < len(screens):
                return screens[idx]
        primary = QApplication.primaryScreen() or screens[0]
        self._sync_refresh_rate(primary)
        return primary

    def _sync_refresh_rate(self, screen: Optional[QScreen]) -> None:
        if screen is not None:
            refresh_hz = float(screen.refreshRate())
            self._animator.set_refresh_rate(refresh_hz)
            self._page_motion_timer.setInterval(refresh_interval_ms(refresh_hz))

    def _target_geometry(self, state: IslandState) -> tuple[QRectF, float]:
        screen = self._target_screen()
        self._sync_refresh_rate(screen)
        s_geom = screen.geometry() if screen else QRect(0, 0, 1920, 1080)

        dock_side = str(self._config.get("general", "dock_side", default="top"))
        app_cfg = self._config.get("appearance", default={})
        scale = max(0.8, min(1.3, float(app_cfg.get("scale", 1.0))))
        off_x = int(app_cfg.get("offset_x", 0))
        off_y = int(app_cfg.get("offset_y", 0))
        shape = str(app_cfg.get("shape", "pill"))
        notch = shape == "notch"
        edge_pad = 0 if notch else 8

        sizes = self._config.get("sizes", default={})
        if state == IslandState.IDLE:
            w = float(sizes.get("idle_width", 164)) * scale
            h = float(sizes.get("idle_height", 32)) * scale
        elif state == IslandState.COMPACT:
            w = float(sizes.get("compact_width", 290)) * scale
            if self._compact_active_child is not None:
                hint = self._compact_active_child.property("compactWidthHint")
                if isinstance(hint, (int, float)) and hint > 0:
                    w = min(w, float(hint) * scale)
            h = float(sizes.get("compact_height", 42)) * scale
        else:
            w = float(sizes.get("expanded_width", 440)) * scale
            h = float(sizes.get("expanded_height", 230)) * scale

        w = min(w, float(s_geom.width() - 32))
        h = min(h, float(s_geom.height() - 32))

        if dock_side == "top":
            x = s_geom.x() + (s_geom.width() - w) / 2.0 + off_x
            y = float(s_geom.y() + edge_pad + off_y)
        elif dock_side == "bottom":
            x = s_geom.x() + (s_geom.width() - w) / 2.0 + off_x
            y = float(s_geom.y() + s_geom.height() - h - edge_pad + off_y)
        elif dock_side == "left":
            x = float(s_geom.x() + edge_pad + off_x)
            y = s_geom.y() + (s_geom.height() - h) / 2.0 + off_y
        else:  # right
            x = float(s_geom.x() + s_geom.width() - w - edge_pad + off_x)
            y = s_geom.y() + (s_geom.height() - h) / 2.0 + off_y

        if notch:
            base_r = float(sizes.get("notch_radius", 16)) * scale
        elif shape == "rounded-rect":
            base_r = min(10.0 * scale, float(sizes.get("corner_radius", 18)) * scale)
        else:
            base_r = float(sizes.get("corner_radius", 18)) * scale
        radius = min(base_r, w / 2.0, h / 2.0)
        return QRectF(x, y, w, h), radius

    def _tucked_geometry(self, _state: IslandState, screen: Optional[QScreen] = None) -> tuple[QRectF, float]:
        screen = screen or self._target_screen()
        s_geom = screen.geometry() if screen else QRect(0, 0, 1920, 1080)
        dock_side = str(self._config.get("general", "dock_side", default="top"))
        el = self._config.get("edge_line", default={})
        length = float(el.get("length", 120))
        thick = float(el.get("thickness", 4))
        line_off = float(el.get("offset", 0))
        inset = 1.0

        if dock_side == "top":
            w = min(length, float(s_geom.width() - 32))
            h = thick
            x = s_geom.x() + (s_geom.width() - w) / 2.0 + line_off
            y = float(s_geom.y()) + inset
        elif dock_side == "bottom":
            w = min(length, float(s_geom.width() - 32))
            h = thick
            x = s_geom.x() + (s_geom.width() - w) / 2.0 + line_off
            y = float(s_geom.y() + s_geom.height()) - h - inset
        elif dock_side == "left":
            w = thick
            h = min(length, float(s_geom.height() - 32))
            x = float(s_geom.x()) + inset
            y = s_geom.y() + (s_geom.height() - h) / 2.0 + line_off
        else:  # right
            w = thick
            h = min(length, float(s_geom.height() - 32))
            x = float(s_geom.x() + s_geom.width()) - w - inset
            y = s_geom.y() + (s_geom.height() - h) / 2.0 + line_off

        radius = min(w, h) / 2.0
        return QRectF(x, y, w, h), radius

    def _edge_hit_rect_for_screen(self, screen: Optional[QScreen] = None) -> QRect:
        screen = screen or self._target_screen()
        s_geom = screen.geometry() if screen else QRect(0, 0, 1920, 1080)
        dock_side = str(self._config.get("general", "dock_side", default="top"))
        el = self._config.get("edge_line", default={})
        line_len = int(el.get("length", 120))
        line_off = int(el.get("offset", 0))
        hit_thickness = 14

        if dock_side in ("top", "bottom"):
            span = min(line_len + 40, max(80, s_geom.width() - 16))
            x = s_geom.x() + (s_geom.width() - span) // 2 + line_off
            y = s_geom.y() if dock_side == "top" else (s_geom.y() + s_geom.height() - hit_thickness)
            return QRect(x, y, span, hit_thickness)

        span = min(line_len + 40, max(80, s_geom.height() - 16))
        y = s_geom.y() + (s_geom.height() - span) // 2 + line_off
        x = s_geom.x() if dock_side == "left" else (s_geom.x() + s_geom.width() - hit_thickness)
        return QRect(x, y, hit_thickness, span)

    def _edge_trigger_rect(self) -> QRect:
        return self._edge_hit_rect_for_screen()

    def _clear_follow_strips(self) -> None:
        for strip in self._follow_strips:
            strip.close()
            strip.deleteLater()
        self._follow_strips.clear()

    def _sync_follow_strips(self) -> None:
        self._clear_follow_strips()
        if (
            not self._edge_tucked
            or self._paused
            or self._auto_hidden
            or self._manually_hidden
        ):
            return
        mon = str(self._config.get("general", "monitor", default="primary")).lower()
        if mon != "follow_mouse":
            return
        screens = QApplication.screens()
        if len(screens) <= 1:
            return
        cur = self._target_screen()
        for scr in screens:
            if scr is cur:
                continue
            strip = _FollowSensorStrip(scr)
            strip.setGeometry(self._edge_hit_rect_for_screen(scr))
            strip.hovered.connect(self._on_follow_strip_hovered)
            strip.show()
            self._follow_strips.append(strip)

    def _on_follow_strip_hovered(self, screen: QScreen) -> None:
        if self._paused or self._auto_hidden or self._manually_hidden:
            return
        self._follow_screen = screen
        self._evaluate_edge_line_color()
        if self._edge_tucked:
            bar_rect, bar_radius = self._tucked_geometry(IslandState.IDLE, screen)
            self._animator.snap(bar_rect, bar_radius, opacity=1.0)
            self._apply_tucked_hit_window(bar_rect, screen)
            self._sync_follow_strips()
            self._schedule_edge_reveal()

    def _apply_tucked_hit_window(self, bar_rect: QRectF, screen: Optional[QScreen] = None) -> None:
        hit_rect = self._edge_hit_rect_for_screen(screen)
        self.setGeometry(hit_rect)
        self._pill_rect = QRectF(
            bar_rect.x() - hit_rect.x(),
            bar_rect.y() - hit_rect.y(),
            bar_rect.width(),
            bar_rect.height(),
        )
        self.update()

    def _evaluate_edge_line_color(self) -> None:
        el = self._config.get("edge_line", default={})
        choice = str(el.get("color", "auto")).strip()
        low = choice.lower()
        if low == "white":
            self._edge_line_color = QColor("#FFFFFF")
            return
        if low == "black":
            self._edge_line_color = QColor("#000000")
            return
        if low != "auto":
            parsed = QColor(choice)
            if parsed.isValid():
                self._edge_line_color = parsed
                return

        # "auto": sample pixels immediately beside the edge line
        screen = self._target_screen()
        if screen is None:
            self._edge_line_color = QColor("#FFFFFF")
            return
        try:
            bar_rect, _ = self._tucked_geometry(IslandState.IDLE, screen)
            dock_side = str(self._config.get("general", "dock_side", default="top"))
            s_geom = screen.geometry()
            bx = int(round(bar_rect.x())) - s_geom.x()
            by = int(round(bar_rect.y())) - s_geom.y()
            bw = max(4, int(round(bar_rect.width())))
            bh = max(4, int(round(bar_rect.height())))
            if dock_side == "top":
                sx, sy, sw, sh = bx, by + bh + 4, bw, 4
            elif dock_side == "bottom":
                sx, sy, sw, sh = bx, max(0, by - 8), bw, 4
            elif dock_side == "left":
                sx, sy, sw, sh = bx + bw + 4, by, 4, bh
            else:
                sx, sy, sw, sh = max(0, bx - 8), by, 4, bh

            img = screen.grabWindow(0, s_geom.x() + sx, s_geom.y() + sy, sw, sh).toImage()
            if img.isNull() or img.width() <= 0 or img.height() <= 0:
                return
            w_px, h_px = img.width(), img.height()
            step_x = max(1, w_px // 12)
            step_y = max(1, h_px // 4)
            lum_sum = 0.0
            cnt = 0
            for py in range(0, h_px, step_y):
                for px in range(0, w_px, step_x):
                    c = img.pixelColor(px, py)
                    lum_sum += 0.2126 * c.redF() + 0.7152 * c.greenF() + 0.0722 * c.blueF()
                    cnt += 1
            mean_lum = lum_sum / max(1, cnt)
            self._edge_line_color = QColor("#000000") if mean_lum > 0.5 else QColor("#FFFFFF")
        except Exception:
            self._edge_line_color = QColor("#FFFFFF")

    def _on_display_or_wallpaper_changed(self) -> None:
        self._evaluate_edge_line_color()
        if self._edge_tucked and not self._animator.is_running:
            bar_rect, bar_radius = self._tucked_geometry(IslandState.IDLE)
            self._animator.snap(bar_rect, bar_radius, opacity=1.0)
            self._apply_tucked_hit_window(bar_rect)
            self._sync_follow_strips()
        self.update()

    def _is_cursor_interacting(self) -> bool:
        if self._pinned or self._menu_open or self._drag_start_x is not None:
            return True
        gpos = QCursor.pos()
        if self._edge_trigger_rect().contains(gpos):
            return True
        if self.isVisible():
            local = self.mapFromGlobal(gpos)
            if self._point_in_pill(local, margin=8):
                return True
        return False

    def _schedule_edge_reveal(self) -> None:
        if not self._edge_tucked or self._paused or self._auto_hidden or self._manually_hidden:
            return
        if self._edge_reveal_timer.isActive():
            return
        delay = int(self._config.get("edge_line", "reveal_delay_ms", default=60))
        if delay <= 0:
            self._on_edge_reveal_timeout()
        else:
            self._edge_reveal_timer.start(delay)

    def _on_edge_hide_timeout(self) -> None:
        if self._pinned or self._menu_open or self._activities.current is not None:
            return
        if self._is_cursor_interacting():
            return
        self._tuck_to_edge()

    def _tuck_to_edge(self) -> None:
        if self._edge_tucked:
            return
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
        self._animator.animate_to(rect, radius, opacity=1.0)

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
        self._apply_tucked_hit_window(rect)
        self.setWindowOpacity(1.0)
        if not (self._paused or self._auto_hidden or self._manually_hidden):
            super().show()
            self._sync_follow_strips()

    def _on_edge_reveal_timeout(self) -> None:
        if not self._edge_tucked or self._paused or self._auto_hidden or self._manually_hidden:
            return
        gpos = QCursor.pos()
        if not self.underMouse() and not self._edge_trigger_rect().contains(gpos):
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
        win_x = int(round(pill_rect.x()))
        win_y = int(round(pill_rect.y()))
        win_w = max(2, int(round(pill_rect.width())))
        win_h = max(2, int(round(pill_rect.height())))
        self.setGeometry(win_x, win_y, win_w, win_h)
        self._pill_rect = QRectF(0.0, 0.0, float(win_w), float(win_h))
        self.setWindowOpacity(opacity)
        self.update()

    def _on_anim_finished(self) -> None:
        if self._edge_tucked:
            bar_rect, _ = self._tucked_geometry(IslandState.IDLE)
            self._apply_tucked_hit_window(bar_rect)
            self._sync_follow_strips()
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        if self._pill_rect.isEmpty():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = self._pill_rect
        r = self._corner_radius
        dock_side = str(self._config.get("general", "dock_side", default="top"))
        shape = str(self._config.get("appearance", "shape", default="pill"))
        notch = shape == "notch"

        # Tiny edge-flush blade rendering (alpha=1 hit strip + solid rounded bar + privacy dots)
        if self._edge_tucked:
            painter.fillRect(self.rect(), QColor(0, 0, 0, 1))
            if not bool(self._config.get("edge_line", "hide_when_idle", default=False)):
                line_r = min(rect.width(), rect.height()) / 2.0
                line_path = QPainterPath()
                line_path.addRoundedRect(rect, line_r, line_r)
                painter.setPen(Qt.PenStyle.NoPen)
                c = QColor(self._edge_line_color)
                c.setAlphaF(0.95 if self._hovered else 0.85)
                painter.fillPath(line_path, c)
            self._paint_privacy_dots(painter, rect, tucked=True, dock_side=dock_side)
            return

        path = self._build_shell_path(rect, r, dock_side, notch)
        painter.setPen(Qt.PenStyle.NoPen)

        # Keep the shell flat while allowing an optional hairline and live-state pulse.
        opacity = float(self._theme.data.get("opacity", 0.96))
        bg = self._theme.color("background", opacity)
        painter.fillPath(path, bg)

        if self._pressed:
            painter.save()
            painter.setClipPath(path)
            painter.fillRect(rect, self._theme.color("surface", 0.35))
            painter.restore()
        elif self._hovered and self._state != IslandState.EXPANDED:
            painter.save()
            painter.setClipPath(path)
            hover_tint = QColor(0, 0, 0, 12) if self._theme.is_light() else QColor(255, 255, 255, 12)
            painter.fillRect(rect, hover_tint)
            painter.restore()

        live = bool(self._activities.current) or self._cam_active or self._mic_active
        if (
            bool(self._config.get("animation", "active_glow", default=False))
            and live
            and self._state in (IslandState.COMPACT, IslandState.EXPANDED)
        ):
            glow = self._theme.color("accent_glow")
            pulse = 0.55 + 0.45 * math.sin((time.monotonic() - self._glow_started_mono) * math.tau / 1.8)
            glow.setAlphaF(glow.alphaF() * max(0.0, pulse))
            if glow.alpha() > 0:
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(glow, 3.0))
                painter.drawPath(path)

        if bool(self._config.get("appearance", "border", default=False)):
            border = self._theme.color("border")
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(border, 1.0))
            painter.drawPath(path)

        self._paint_privacy_dots(painter, rect, tucked=False, dock_side=dock_side)

    def set_privacy_indicators(self, cam_active: bool, mic_active: bool) -> None:
        if (cam_active, mic_active) != (self._cam_active, self._mic_active):
            self._cam_active = cam_active
            self._mic_active = mic_active
            self._sync_active_glow_timer()
            self.update()

    def _paint_privacy_dots(
        self, painter: QPainter, rect: QRectF, tucked: bool, dock_side: str
    ) -> None:
        dots: list[QColor] = []
        if self._cam_active:
            dots.append(QColor("#22C55E"))  # webcam green
        if self._mic_active:
            dots.append(QColor("#F97316"))  # mic orange
        if not dots:
            return
        painter.setPen(Qt.PenStyle.NoPen)
        d = 5.0 if tucked else 6.0
        gap = 4.0
        if tucked and dock_side in ("left", "right"):
            cy = rect.bottom() + 6.0
            cx = rect.center().x()
            for i, col in enumerate(dots):
                painter.setBrush(col)
                painter.drawEllipse(QRectF(cx - d / 2.0, cy + i * (d + gap), d, d))
        elif tucked:
            cx = rect.right() + 6.0
            cy = rect.center().y()
            for i, col in enumerate(dots):
                painter.setBrush(col)
                painter.drawEllipse(QRectF(cx + i * (d + gap), cy - d / 2.0, d, d))
        else:
            right_x = rect.right() - 10.0
            top_y = rect.top() + 8.0
            for i, col in enumerate(dots):
                painter.setBrush(col)
                painter.drawEllipse(QRectF(right_x - (i + 1) * (d + gap), top_y, d, d))

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls() and any(m.id == "file_tray" for m in self._modules):
            event.acceptProposedAction()
            self.show_module_page("file_tray")

    def dropEvent(self, event: QDropEvent) -> None:
        if event.mimeData().hasUrls() and any(m.id == "file_tray" for m in self._modules):
            paths = [u.toLocalFile() for u in event.mimeData().urls() if u.toLocalFile()]
            if paths:
                self._bus.emit("file_tray_dropped", paths)
                self.show_module_page("file_tray")
            event.acceptProposedAction()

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
            self._schedule_edge_reveal()
            return
        in_pill = self._point_in_pill(event.position().toPoint())
        self._set_hovered(in_pill)
        if in_pill:
            self._schedule_hover_expand()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        super().mouseMoveEvent(event)
        if self._edge_tucked:
            self._set_hovered(True)
            self._schedule_edge_reveal()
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
        self._edge_reveal_timer.stop()
        self._set_hovered(False)
        if self._pressed:
            self._pressed = False
            self.update()
        if not self._pinned and not self._menu_open and not self._edge_tucked:
            if self._state in (IslandState.EXPANDED, IslandState.IDLE):
                self._collapse_after_leave()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        pos = event.position().toPoint()
        if not self._edge_tucked and not self._point_in_pill(pos):
            super().mousePressEvent(event)
            return

        if event.button() == Qt.MouseButton.MiddleButton:
            if self._config.get("behavior", "middle_click_play_pause", default=True):
                self._bus.emit("media_action", "play_pause")
                self._bus.emit("island_interacted", "middle_click")
            event.accept()
            return

        if event.button() == Qt.MouseButton.LeftButton:
            if self._edge_tucked:
                self._edge_reveal_timer.stop()
                if self._config.get("behavior", "click_to_pin", default=True):
                    self._pinned = True
                    self._sync_header_icons()
                    apply_tool_window_style(int(self.winId()), no_activate=False)
                self.set_state(IslandState.EXPANDED)
                if self._pinned:
                    self.activateWindow()
                    self.setFocus()
                event.accept()
                return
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
                if self._config.get("behavior", "click_to_pin", default=True):
                    self.toggle_pin()
        super().mouseReleaseEvent(event)

    def activate_for_input(self) -> None:
        """Temporarily allow OS focus activation for text/IME input inside the island."""
        apply_tool_window_style(int(self.winId()), no_activate=False)
        self.activateWindow()

    def eventFilter(self, watched, event) -> bool:
        if (
            event.type() == QEvent.Type.FocusIn
            and isinstance(watched, (QLineEdit, QPlainTextEdit, QTextEdit))
            and self.isAncestorOf(watched)
        ):
            self.activate_for_input()
        elif (
            event.type() == QEvent.Type.Wheel
            and self._state == IslandState.EXPANDED
            and not self._edge_tucked
            and isinstance(watched, QWidget)
            and (watched is self or self.isAncestorOf(watched))
        ):
            if self._handle_expanded_wheel(watched, event):
                event.accept()
                return True
        return super().eventFilter(watched, event)

    def _is_header_or_dots_widget(self, w: QWidget) -> bool:
        cur: Optional[QWidget] = w
        while cur is not None:
            if cur in (self._expanded_header_widget, self._footer_widget, self._dots_bar):
                return True
            if cur is self:
                break
            cur = cur.parentWidget()
        return False

    @staticmethod
    def _find_scrollable_ancestor(w: QWidget, stop_at: QWidget) -> Optional[QAbstractScrollArea]:
        cur: Optional[QWidget] = w
        while cur is not None and cur is not stop_at:
            if isinstance(cur, QAbstractScrollArea):
                vbar = cur.verticalScrollBar()
                hbar = cur.horizontalScrollBar()
                if (vbar and vbar.maximum() > vbar.minimum()) or (hbar and hbar.maximum() > hbar.minimum()):
                    return cur
            cur = cur.parentWidget()
        return None

    def _handle_expanded_wheel(self, target_widget: QWidget, event: QWheelEvent) -> bool:
        if len(self._page_modules) <= 1:
            return False
        self._sync_refresh_rate(self._target_screen())
        dx = int(event.angleDelta().x())
        dy = int(event.angleDelta().y())
        pixel = event.pixelDelta()
        px, py = int(pixel.x()), int(pixel.y())
        has_pixels = px != 0 or py != 0
        primary = (px if abs(px) > abs(py) else py) if has_pixels else (dx if abs(dx) > abs(dy) else dy)
        phase = event.phase()
        phase_names = {
            Qt.ScrollPhase.ScrollBegin: "begin",
            Qt.ScrollPhase.ScrollUpdate: "update",
            Qt.ScrollPhase.ScrollEnd: "end",
            Qt.ScrollPhase.ScrollMomentum: "momentum",
        }
        phase_name = phase_names.get(phase, "none")
        self._log_page_input(dx, dy, px, py, phase_name, "received")
        if not self._page_motion.momentum.accepts(phase_name):
            self._log_page_input(dx, dy, px, py, phase_name, "momentum-suppressed")
            return True

        if primary == 0 and phase_name not in ("begin", "end"):
            return False

        now = time.monotonic()
        if phase_name == "begin":
            self._page_motion.momentum.begin()
            if self._is_header_or_dots_widget(target_widget):
                self._page_motion.begin_touch(now)
                self._page_motion_last_tick = now
                self._page_motion_timer.start()
                self._log_page_input(dx, dy, px, py, phase_name, "begin")
                return True
            return False

        # Trackpad deltas stay continuous; mouse wheel detents are queued as page steps.
        is_touch_update = has_pixels or phase_name in ("update", "end")
        if is_touch_update and phase_name != "end":
            if not self._is_header_or_dots_widget(target_widget):
                sa = self._find_scrollable_ancestor(target_widget, self._page_stack)
                if sa is not None:
                    use_h = abs(px or dx) > abs(py or dy) and sa.horizontalScrollBar().maximum() > sa.horizontalScrollBar().minimum()
                    bar = sa.horizontalScrollBar() if use_h else sa.verticalScrollBar()
                    moving_forward = primary < 0
                    at_end = (bar.value() >= bar.maximum()) if moving_forward else (bar.value() <= bar.minimum())
                    if not at_end:
                        self._was_at_scroll_end = False
                        self._wheel_accum = 0
                        return False
                    if not self._was_at_scroll_end:
                        self._was_at_scroll_end = True
                        self._last_scroll_end_mono = now
                        self._wheel_accum = 0
                        self._log_page_input(dx, dy, px, py, phase_name, "scroll-boundary")
                        return True
                    if now - self._last_scroll_end_mono < 0.180:
                        return True
                else:
                    self._was_at_scroll_end = False
            else:
                self._was_at_scroll_end = False

            if primary == 0:
                return True
            invert = bool(self._config.get("behavior", "scroll_invert", default=False))
            scroll_delta = -float(primary)
            if invert:
                scroll_delta = -scroll_delta
            smoothing = float(self._config.get("behavior", "scroll_smoothing", default=0.55))
            page_span = max(180.0, float(self._page_stack.width()) * (0.72 + 0.22 * smoothing))
            delta_pages = scroll_delta / page_span if has_pixels else scroll_delta / 120.0
            self._page_motion.touch_delta(delta_pages, now, bool(self._config.get("behavior", "scroll_wrap", default=True)))
            self._page_motion_direction = 1 if delta_pages >= 0 else -1
            self._page_motion_last_tick = now
            self._page_motion_timer.start()
            self._log_page_input(dx, dy, px, py, phase_name, "touch-update")
            return True

        if phase_name == "end":
            self._page_motion.settle_touch(
                now,
                float(self._config.get("behavior", "snap_strength", default=0.5)),
                bool(self._config.get("behavior", "scroll_wrap", default=True)),
            )
            self._page_motion_last_tick = now
            self._page_motion_timer.start()
            self._log_page_input(dx, dy, px, py, phase_name, "touch-end")
            return True

        if primary == 0:
            return False

        # Wheel over header or bottom dots always switches pages immediately
        if not self._is_header_or_dots_widget(target_widget):
            sa = self._find_scrollable_ancestor(target_widget, self._page_stack)
            if sa is not None:
                use_h = abs(dx) > abs(dy) and sa.horizontalScrollBar().maximum() > sa.horizontalScrollBar().minimum()
                bar = sa.horizontalScrollBar() if use_h else sa.verticalScrollBar()
                moving_forward = primary < 0
                at_end = (bar.value() >= bar.maximum()) if moving_forward else (bar.value() <= bar.minimum())
                if not at_end:
                    self._was_at_scroll_end = False
                    self._wheel_accum = 0
                    return False
                if not self._was_at_scroll_end:
                    self._was_at_scroll_end = True
                    self._last_scroll_end_mono = now
                    self._wheel_accum = 0
                    self._log_page_input(dx, dy, px, py, phase_name, "scroll-boundary")
                    return True
                if (now - self._last_scroll_end_mono) < 0.180:
                    self._wheel_accum = 0
                    return True
            else:
                self._was_at_scroll_end = False
        else:
            self._was_at_scroll_end = False

        step_dir = 1 if primary < 0 else -1
        self._wheel_accum += primary
        notches = abs(self._wheel_accum) // 120
        if notches:
            self._wheel_accum -= (120 * notches) * (1 if self._wheel_accum > 0 else -1)
            self._page_frame_times.clear()
            invert = bool(self._config.get("behavior", "scroll_invert", default=False))
            if invert:
                step_dir = -step_dir
            self._page_motion.queue_wheel(
                step_dir,
                int(notches),
                bool(self._config.get("behavior", "scroll_wrap", default=True)),
                now,
            )
            self._page_motion_direction = step_dir
            self._page_motion_last_tick = now
            self._page_motion_timer.start()
            self._log_page_input(dx, dy, px, py, phase_name, f"wheel-{int(notches)}")
        return True

    def _log_page_input(self, dx: int, dy: int, px: int, py: int, phase: str, action: str) -> None:
        if bool(self._config.get("debug", "page_input", default=False)):
            log.debug(
                "Page input angle=(%d,%d) pixel=(%d,%d) phase=%s action=%s",
                dx,
                dy,
                px,
                py,
                phase,
                action,
            )

    def _cancel_page_motion(self) -> None:
        if not hasattr(self, "_page_motion_timer"):
            return
        self._page_motion_timer.stop()
        current = max(0, self._page_stack.currentIndex())
        self._page_motion.set_pages(max(1, len(self._page_modules)), current)
        self._page_stack.finish_motion(current)
        self._page_motion_pair = None
        self._page_frame_times.clear()

    def _advance_page_motion(self) -> None:
        if len(self._page_modules) <= 1:
            self._page_motion_timer.stop()
            return
        now = time.monotonic()
        dt = max(0.001, now - self._page_motion_last_tick)
        self._page_motion_last_tick = now
        wrap = bool(self._config.get("behavior", "scroll_wrap", default=True))

        if self._page_motion.gesture_active:
            if self._page_motion.settle_if_idle(
                now,
                float(self._config.get("behavior", "snap_strength", default=0.5)),
                wrap,
            ):
                self._log_page_input(0, 0, 0, 0, "idle", "touch-idle-settle")

        if not self._page_motion.gesture_active and self._effective_page_transition() == "none":
            self._page_motion.position = self._page_motion.target
            self._page_motion.velocity = 0.0

        if self._page_motion.is_animating:
            if bool(self._config.get("debug", "frame_stats", default=False)):
                self._page_frame_times.append(dt * 1000.0)
            smoothing = max(0.0, min(1.0, float(self._config.get("behavior", "scroll_smoothing", default=0.55))))
            stiffness = 740.0 - 620.0 * smoothing
            damping = 14.0 + 40.0 * smoothing
            anim_cfg = self._config.get("animation", default={})
            speed = max(0.5, min(2.0, float(anim_cfg.get("speed", 1.0))))
            self._page_motion.step(dt * speed, stiffness, damping)

        if self._page_motion.gesture_active or self._page_motion.is_animating:
            self._update_page_motion_overlay()
            return

        target_page = self._page_motion.normalize_position(wrap)
        previous = self._page_stack.currentIndex()
        self._page_stack.finish_motion(target_page)
        self._page_motion_pair = None
        self._page_motion_timer.stop()
        if target_page != previous:
            self._show_page_toast(self._page_modules[target_page].name)
            self._bus.emit("island_interacted", "page_step")
        self._log_page_frame_stats()

    def _update_page_motion_overlay(self) -> None:
        count = len(self._page_modules)
        if count <= 1:
            return
        position = self._page_motion.position
        direction = self._page_motion_direction
        if abs(self._page_motion.velocity) > 0.015:
            direction = 1 if self._page_motion.velocity > 0 else -1
        elif abs(self._page_motion.target - position) > 0.002:
            direction = 1 if self._page_motion.target > position else -1

        if direction > 0:
            old_raw = math.floor(position)
            new_raw = old_raw + 1
            progress = position - old_raw
        else:
            old_raw = math.ceil(position)
            new_raw = old_raw - 1
            progress = old_raw - position
        if not bool(self._config.get("behavior", "scroll_wrap", default=True)):
            old_raw = max(0, min(count - 1, old_raw))
            new_raw = max(0, min(count - 1, new_raw))
        old_idx, new_idx = old_raw % count, new_raw % count
        if old_idx == new_idx:
            self._page_stack.clear_motion_frame()
            self._page_motion_pair = None
            return

        for idx in (old_idx, new_idx):
            self._ensure_page_populated(idx)
        old_widget = self._page_stack.widget(old_idx)
        new_widget = self._page_stack.widget(new_idx)
        if old_widget is None or new_widget is None:
            return
        size = self._page_stack.size()
        old_widget.resize(size)
        new_widget.resize(size)
        pair = (old_idx, new_idx)
        if pair != self._page_motion_pair:
            old_pix = old_widget.grab()
            new_pix = new_widget.grab()
        else:
            old_pix = QPixmap()
            new_pix = QPixmap()
        mode = self._effective_page_transition()
        self._page_stack.set_motion_frame(
            old_idx,
            new_idx,
            old_pix,
            new_pix,
            max(0.0, min(1.0, progress)),
            direction,
            mode,
        )
        self._page_motion_pair = (old_idx, new_idx)

    def _log_page_frame_stats(self) -> None:
        if not self._page_frame_times:
            return
        summary = summarize_frame_intervals(self._page_frame_times)
        self._page_frame_times.clear()
        if summary is None:
            return
        log.info(
            "Page animation callback interval: p50=%.2f ms p95=%.2f ms p99=%.2f ms worst=%.2f ms (%d samples)",
            summary.p50_ms,
            summary.p95_ms,
            summary.p99_ms,
            summary.worst_ms,
            summary.count,
        )

    def _collect_page_frame_sample(self, elapsed_ms: float) -> None:
        if bool(self._config.get("debug", "frame_stats", default=False)):
            self._page_frame_times.append(float(elapsed_ms))

    def wheelEvent(self, event: QWheelEvent) -> None:
        if self._state == IslandState.EXPANDED and not self._edge_tucked and self._point_in_pill(event.position().toPoint()):
            if self._handle_expanded_wheel(self, event):
                event.accept()
                return
        super().wheelEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            if self._pinned or self._state == IslandState.EXPANDED:
                self._pinned = False
                self._sync_header_icons()
                apply_tool_window_style(int(self.winId()), no_activate=True)
                if self._activities.current:
                    self.set_state(IslandState.COMPACT)
                else:
                    self._tuck_to_edge()
                event.accept()
                return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event) -> None:
        if not self._edge_tucked and not self._point_in_pill(event.pos()):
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

        shape_menu = menu.addMenu("Shape")
        cur_shape = str(self._config.get("appearance", "shape", default="pill"))
        for sh in ("pill", "notch", "rounded-rect"):
            act = shape_menu.addAction(sh.replace("-", " ").title())
            act.setCheckable(True)
            act.setChecked(sh == cur_shape)
            act.triggered.connect(lambda _=False, s=sh: self._config.set_value(s, "appearance", "shape"))

        edge_hide_act = menu.addAction("Hide Line Completely When Idle")
        edge_hide_act.setCheckable(True)
        edge_hide_act.setChecked(bool(self._config.get("edge_line", "hide_when_idle", default=False)))
        edge_hide_act.triggered.connect(
            lambda checked: self._config.set_value(checked, "edge_line", "hide_when_idle")
        )

        mascot_act = menu.addAction("Show Buddy Character")
        mascot_act.setCheckable(True)
        mascot_act.setChecked(
            bool(self._config.get("module_settings", "mascot", "enabled", default=False))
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
        pause_act = menu.addAction("Show Island" if self._paused else "Hide Island")
        pause_act.triggered.connect(lambda: self.set_paused(not self._paused))

        settings_act = menu.addAction("Settings...")
        settings_act.triggered.connect(self.settings_requested.emit)

        menu.addSeparator()
        quit_act = menu.addAction("Quit Edge Island")
        quit_act.triggered.connect(self.quit_requested.emit)

        menu.exec(event.globalPos())
        self._menu_open = False
        if not self._pinned and not self.underMouse() and not self._edge_tucked:
            self._collapse_after_leave()

    def changeEvent(self, event: QEvent) -> None:
        if (
            event.type() == QEvent.Type.ActivationChange
            and not self.isActiveWindow()
            and self._pinned
            and not self._menu_open
            and time.monotonic() >= self._pin_grace_until
        ):
            self._pinned = False
            self._sync_header_icons()
            apply_tool_window_style(int(self.winId()), no_activate=True)
            if self._activities.current:
                self.set_state(IslandState.COMPACT)
            else:
                self._tuck_to_edge()
        super().changeEvent(event)

    def _schedule_hover_expand(self) -> None:
        if not self._config.get("behavior", "hover_expand", default=True):
            return
        if self._state == IslandState.EXPANDED or self._hover_timer.isActive():
            return
        delay = int(self._config.get("behavior", "hover_delay_ms", default=160))
        self._hover_timer.start(delay)

    def _on_hover_timeout(self) -> None:
        if self._auto_hidden or self._paused:
            return
        gpos = self.cursor().pos()
        local = self.mapFromGlobal(gpos)
        if self._point_in_pill(local) or self._edge_trigger_rect().contains(gpos):
            self.set_state(IslandState.EXPANDED)

    def _collapse_after_leave(self) -> None:
        if self._pinned or self._menu_open or self._edge_tucked:
            return
        delay = int(self._config.get("edge_line", "collapse_delay_ms", default=450))
        self._collapse_timer.start(delay)

    def _on_collapse_timeout(self) -> None:
        if self._pinned or self._menu_open or self._edge_tucked:
            return
        if self._is_cursor_interacting():
            return
        if self._activities.current:
            self.set_state(IslandState.COMPACT)
        else:
            self._tuck_to_edge()

    def _on_activity_changed(self, activity: Optional[Activity]) -> None:
        self._sync_active_glow_timer()
        # Clear old compact child
        if self._compact_active_child is not None:
            self._compact_layout.removeWidget(self._compact_active_child)
            self._compact_active_child.hide()
            self._compact_active_child = None

        if activity is None:
            self._compact_fallback.setText("")
            self._compact_fallback.show()
            if not self._pinned and self._state == IslandState.COMPACT:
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

    def _on_page_changed(self, idx: int) -> None:
        if not self._page_motion_timer.isActive():
            self._page_motion.set_pages(max(1, len(self._page_modules)), max(0, idx))
        if 0 <= idx < len(self._page_modules):
            if self._state == IslandState.EXPANDED:
                self._ensure_page_populated(idx)
            mod = self._page_modules[idx]
            self._page_title.setText(mod.name)
            self._dots_bar.set_pages(len(self._page_modules), idx)
            self._bus.emit("current_page_changed", mod.id)
            if bool(self._config.get("behavior", "remember_last_page", default=True)):
                self._last_page_save_timer.start()
        else:
            self._page_title.setText("Edge Island")
            self._dots_bar.set_pages(1, 0)
            self._bus.emit("current_page_changed", "")

    def _refresh_idle_summary(self) -> None:
        if self._safe_mode_notice:
            return
        accent = self._theme.data.get("accent", "#5B8CFF")
        self._idle_dot.setStyleSheet(
            f"background-color: {accent}; border-radius: 4px;"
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

    def _system_reduced_motion(self) -> bool:
        return system_reduced_motion()

    def _effective_page_transition(self) -> str:
        anim = self._config.get("animation", default={})
        mode = str(anim.get("page_transition", "slide_fade"))
        reduce_motion = str(anim.get("reduce_motion", "auto"))
        if reduce_motion == "on" or (reduce_motion == "auto" and self._system_reduced_motion()):
            return "none"
        return mode if mode in ("slide_fade", "slide", "fade", "none") else "slide_fade"

    def _configure_page_transitions(self) -> None:
        anim = self._config.get("animation", default={})
        speed = max(0.5, min(2.0, float(anim.get("speed", 1.0))))
        self._page_stack.configure_transition(self._effective_page_transition(), round(180 / speed))

    def _sync_active_glow_timer(self) -> None:
        enabled = bool(self._config.get("animation", "active_glow", default=False))
        live = bool(self._activities.current) or self._cam_active or self._mic_active
        should_run = enabled and live and self._state in (IslandState.COMPACT, IslandState.EXPANDED)
        if should_run and not self._active_glow_timer.isActive():
            self._glow_started_mono = time.monotonic()
            self._active_glow_timer.start()
        elif not should_run and self._active_glow_timer.isActive():
            self._active_glow_timer.stop()

    def _sync_header_icons(self) -> None:
        fg = str(self._theme.data.get("text_primary", "#F4F6FB"))
        accent = str(self._theme.data.get("accent", "#5B8CFF"))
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
        self._dots_bar.set_colors(
            self._theme.color("text_primary"),
            self._theme.color("text_secondary"),
        )
        self._sync_header_icons()
        self.update()

    def _on_config_reloaded(self, _event: str, _data: Any) -> None:
        theme_name = str(self._config.get("general", "theme", default="default"))
        if theme_name != self._theme.current_name:
            self._theme.load_theme(theme_name, emit=False)
            self._apply_theme()
        self._configure_animator()
        self._configure_page_transitions()
        self._sync_active_glow_timer()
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
            rect, radius = self._target_geometry(self._state)
            self._animator.animate_to(rect, radius, opacity=1.0)
        self.update()

    def _on_theme_reloaded(self, _event: str, _data: Any) -> None:
        self._evaluate_edge_line_color()
        self._apply_theme()
