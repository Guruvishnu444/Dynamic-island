"""Frameless, translucent, animated Dynamic Island shell window."""

from __future__ import annotations

from enum import Enum
import math
import time
from typing import Any, Optional

from PySide6.QtCore import (
    QAbstractNativeEventFilter,
    QAbstractAnimation,
    QEasingCurve,
    QEvent,
    QPoint,
    QPointF,
    QSignalBlocker,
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
    QPixmap,
    QScreen,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QAbstractScrollArea,
    QApplication,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from edge_island.core.activity_manager import Activity, ActivityManager
from edge_island.core.animator import IslandAnimator, refresh_interval_ms
from edge_island.core.config import DEFAULT_CONFIG, ConfigManager
from edge_island.core.event_bus import EventBus
from edge_island.core.frame_stats import summarize_frame_intervals
from edge_island.core.logger import get_logger
from edge_island.core.module_base import IslandModule
from edge_island.core.scroll_physics import PagePositionController
from edge_island.core.theme import THEME_COLORS, ThemeManager, blend_color, qcolor_from_hex
from edge_island.core.winutil import (
    apply_tool_window_style,
    clear_system_backdrop,
    restore_covered_edge,
    system_reduced_motion,
)
from edge_island.ui.widgets.icons import make_icon, make_pixmap

log = get_logger("island_window")

_WM_SETTINGCHANGE = 0x001A
_WM_DISPLAYCHANGE = 0x007E

_PAGE_ICONS = {
    "media": "music", "sticky_notes": "pages", "timer": "timer",
    "calendar": "calendar", "system_stats": "pulse", "clipboard": "clipboard",
    "file_tray": "folder", "lyrics": "music", "weather": "globe", "notifications": "bell",
}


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
    """Mirror the edge target on other monitors in follow_mouse mode."""

    hovered = Signal(object)  # QScreen

    def __init__(self, screen: QScreen, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._screen = screen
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

    def showEvent(self, event) -> None:
        super().showEvent(event)
        apply_tool_window_style(int(self.winId()), no_activate=True)

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        self.hovered.emit(self._screen)

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), qcolor_from_hex(THEME_COLORS["transparent_hit"]))


class PaginationDotsBar(QWidget):
    """Fixed hit areas stay put as the selected module and its color change."""

    page_clicked = Signal(int)
    position_changed = Signal(float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._count = 1
        self._current = 0
        self._active_color = QColor(THEME_COLORS["accent"])
        self._inactive_color = QColor(THEME_COLORS["text_secondary"])
        self._position = 0.0
        self._hover_index = -1
        self._labels: list[str] = []
        self._tabs: list[tuple[str, QColor]] = []
        self.setFixedHeight(36)
        self.setMouseTracking(True)

    def set_tabs(self, tabs: list[tuple[str, QColor]]) -> None:
        self._tabs = tabs
        self.update()

    def set_labels(self, labels: list[str]) -> None:
        self._labels = labels
        self._hover_index = -1

    def set_pages(self, count: int, current: int) -> None:
        self._count = max(1, count)
        self._current = max(0, min(current, self._count - 1))
        self.set_position(float(self._current))

    def set_position(self, position: float) -> None:
        self._position = position % self._count
        self.position_changed.emit(self._position)
        self.update()

    def set_colors(self, active: QColor, inactive: QColor) -> None:
        self._active_color = active
        self._inactive_color = inactive
        self.update()

    def _dot_rects(self) -> list[QRectF]:
        step = min(57.0 if self._tabs else 20.0, self.width() / self._count)
        total_w = (self._count - 1) * step
        cx0 = (self.width() - total_w) / 2.0
        rects: list[QRectF] = []
        for i in range(self._count):
            cx = cx0 + i * step
            rects.append(QRectF(cx - step / 2, 0, step, self.height()))
        return rects

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        index = next((i for i, r in enumerate(self._dot_rects()) if r.contains(event.position())), -1)
        if index != self._hover_index:
            self._hover_index = index
            label = self._labels[index] if 0 <= index < len(self._labels) else ""
            self.setToolTip(f"{label}   Ctrl+{index+1}" if label and index < 9 else label)
            self.setCursor(Qt.CursorShape.PointingHandCursor if index >= 0 else Qt.CursorShape.ArrowCursor)
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover_index = -1
        self.unsetCursor()
        self.update()
        super().leaveEvent(event)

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
        cells = self._dot_rects()
        icons = len(self._tabs) == self._count and self.height() >= 28 and cells[0].width() >= 23
        if icons:
            painter.setBrush(QColor(255, 255, 255, 11))
            painter.drawRoundedRect(QRectF(self.rect()), 14, 14)
        for index, cell in enumerate(cells):
            distance = abs(index - self._position)
            weight = max(0.0, 1.0 - min(distance, self._count - distance))
            hovered = index == self._hover_index
            if icons:
                icon, color = self._tabs[index]
                if weight > 0 or hovered:
                    tint = QColor(color)
                    tint.setAlpha(round(56 * weight) + (18 if hovered else 0))
                    painter.setBrush(tint)
                    painter.drawRoundedRect(cell.adjusted(2, 3, -2, -3), 11, 11)
                center = cell.center()
                painter.setOpacity(1.0 if hovered else 0.72 + 0.28 * weight)
                ink = color if hovered or weight > 0 else blend_color(self._inactive_color, color, 0.58)
                painter.drawPixmap(round(center.x() - 10), round(center.y() - 10),
                                   make_pixmap(icon, ink, 20))
                painter.setOpacity(1.0)
                continue
            height = 6.0 if hovered else 5.0
            width = min(cell.width() * 0.8, height + weight * 10.0)
            mark = QRectF(0, 0, width, height)
            mark.moveCenter(cell.center())
            painter.setOpacity(1.0 if hovered else 0.55)
            painter.setBrush(self._inactive_color)
            painter.drawRoundedRect(mark, height / 2, height / 2)
            if weight > 0:
                painter.setOpacity(weight)
                painter.setBrush(self._tabs[index][1] if index < len(self._tabs) else self._active_color)
                painter.drawRoundedRect(mark, height / 2, height / 2)


class _SlideOverlay(QWidget):
    """Lightweight temporary painter overlay for crisp vertical page slides."""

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

    def clear(self) -> None:
        self.hide()
        self._old_pix = QPixmap()
        self._new_pix = QPixmap()

    def set_mode(self, mode: str) -> None:
        self._mode = mode
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        height = self.height()
        if height <= 0:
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

        if self._mode == "shared_axis_y":
            # Short travel keeps text legible even during a quick swipe.
            height = min(44, round(height * 0.25))
        shift = self._progress * float(height)
        old_y = int(round(-self._direction * shift))
        new_y = int(round(self._direction * (float(height) - shift)))
        if not self._old_pix.isNull():
            p.setOpacity(1.0 - self._progress if self._mode in ("slide_fade", "shared_axis_y") else 1.0)
            p.drawPixmap(0, old_y, self._old_pix)
        if not self._new_pix.isNull():
            p.setOpacity(self._progress if self._mode in ("slide_fade", "shared_axis_y") else 1.0)
            p.drawPixmap(0, new_y, self._new_pix)


class SlidingPageStack(QStackedWidget):
    """QStackedWidget supporting vertical slide transitions."""

    frame_sampled = Signal(float)
    page_position_changed = Signal(float)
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
        self._slide_from = 0
        self._slide_to = 0
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)

    def configure_transition(self, mode: str, duration_ms: int) -> None:
        self._mode = mode if mode in ("shared_axis_y", "slide_fade", "slide", "fade", "none") else "shared_axis_y"
        self._slide_anim.setDuration(max(1, int(duration_ms)))
        if self._mode == "none":
            self.clear_motion_frame()

    def _on_animation_frame(self, value) -> None:
        now = time.monotonic()
        if self._last_frame_at is not None:
            self.frame_sampled.emit((now - self._last_frame_at) * 1000.0)
        self._last_frame_at = now
        self._overlay.set_progress(float(value))
        self.page_position_changed.emit(self._slide_from + (self._slide_to - self._slide_from) * float(value))

    def _on_animation_finished(self) -> None:
        self._last_frame_at = None
        self.clear_motion_frame()
        self.transition_completed.emit()

    def slide_to(self, target_idx: int, direction: int = 1) -> None:
        cur_idx = self.currentIndex()
        if target_idx == cur_idx or target_idx < 0 or target_idx >= self.count():
            return
        self.clear_motion_frame()
        if self._mode == "none" or self.width() <= 10 or not self.isVisible():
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
        self._slide_from, self._slide_to = cur_idx, target_idx
        if abs(target_idx - cur_idx) == self.count() - 1 and (target_idx - cur_idx) * direction < 0:
            self._slide_to = cur_idx + direction
        new_w.hide()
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
            self.currentWidget().hide()
            self._overlay.start(old_pix, new_pix, direction)
            self._motion_pair = pair
        self._overlay._direction = 1 if direction >= 0 else -1
        self._overlay.set_mode(mode)
        self._overlay.set_progress(progress)

    def finish_motion(self, target_idx: int) -> None:
        self.setCurrentIndex(target_idx)
        self.clear_motion_frame()

    def clear_motion_frame(self) -> None:
        self._slide_anim.stop()
        self._motion_pair = None
        self._overlay.clear()
        if self.currentWidget() is not None:
            self.currentWidget().show()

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
        self._pinned: bool = False
        self._paused: bool = False
        self._auto_hidden: bool = False
        self._auto_hide_mode: str = "hide"
        self._manually_hidden: bool = False
        self._edge_tucked: bool = False
        self._panel_target = QPainterPath()
        self._menu_open: bool = False
        self._hovered: bool = False
        self._pressed: bool = False
        self._corner_radius: float = float(self._config.get("sizes", "corner_radius", default=24))
        self._page_tints: list[QColor] = []
        self._shell_tint: QColor | None = None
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
        self._drag_moved: bool = False
        self._pin_grace_until: float = 0.0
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
        self._dots_bar.position_changed.connect(self._blend_page_colors)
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

        # Expanded header: title + pin/settings
        self._expanded_header_widget = QWidget(self._expanded_widget)
        self._expanded_header = QHBoxLayout(self._expanded_header_widget)
        self._expanded_header.setContentsMargins(2, 0, 2, 0)
        self._expanded_header.setSpacing(8)

        self._page_icon = QLabel(self._expanded_header_widget)
        self._page_icon.setFixedSize(26, 26)
        self._page_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._page_title = QLabel("Edge Island", self._expanded_header_widget)
        self._page_title.setObjectName("IslandTitle")
        title_font = QFont()
        title_font.setWeight(QFont.Weight.DemiBold)
        self._page_title.setFont(title_font)

        self._pin_btn = QPushButton("", self._expanded_header_widget)
        self._pin_btn.setProperty("flatHeader", True)
        self._pin_btn.setFixedSize(26, 26)
        self._pin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pin_btn.setCheckable(True)
        self._pin_btn.setToolTip("Pin open")
        self._pin_btn.clicked.connect(self.toggle_pin)

        self._settings_btn = QPushButton("", self._expanded_header_widget)
        self._settings_btn.setProperty("flatHeader", True)
        self._settings_btn.setFixedSize(26, 26)
        self._settings_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._settings_btn.setAccessibleName("Settings")
        self._settings_btn.setToolTip("Open Edge Island settings")
        self._settings_btn.clicked.connect(self.settings_requested.emit)

        self._expanded_header.addWidget(self._page_icon)
        self._expanded_header.addWidget(self._page_title, 1)
        self._expanded_header.addWidget(self._pin_btn)
        self._expanded_header.addWidget(self._settings_btn)
        exp_lay.addWidget(self._expanded_header_widget)

        self._page_stack = SlidingPageStack(self._expanded_widget)
        self._page_stack.currentChanged.connect(self._on_page_changed)
        exp_lay.addWidget(self._page_stack, 1)

        # Keep the navigation targets centered as the current page changes.
        self._footer_widget = QWidget(self._expanded_widget)
        footer_lay = QHBoxLayout(self._footer_widget)
        footer_lay.setContentsMargins(2, 0, 2, 0)
        footer_lay.setSpacing(6)

        self._dots_bar = PaginationDotsBar(self._footer_widget)
        self._dots_bar.page_clicked.connect(self._on_dot_clicked)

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
        apply_tool_window_style(int(self.winId()), no_activate=not self._pinned)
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

    def rebuild_pages(self) -> None:
        """Register lazy page hosts for modules; instantiate expanded_view() only on demand."""
        self._page_motion_timer.stop()
        self._page_stack.finish_motion(max(0, self._page_stack.currentIndex()))
        current_mod_id = None
        idx = self._page_stack.currentIndex()
        if 0 <= idx < len(self._page_modules):
            current_mod_id = self._page_modules[idx].id

        blocker = QSignalBlocker(self._page_stack)
        while self._page_stack.count() > 0:
            w = self._page_stack.widget(0)
            self._page_stack.removeWidget(w)
            if w is not self._empty_page:
                w.takeWidget()
                w.deleteLater()

        self._page_modules.clear()
        self._page_hosts.clear()
        self._page_populated.clear()

        for mod in self._modules:
            if type(mod).expanded_view is IslandModule.expanded_view:
                continue
            host = QScrollArea(self._page_stack)
            host.setFrameShape(QScrollArea.Shape.NoFrame)
            host.setWidgetResizable(True)
            self._page_modules.append(mod)
            self._page_hosts.append(host)
            self._page_stack.addWidget(host)

        self._dots_bar.set_labels([module.name for module in self._page_modules])
        self._refresh_tab_colors()
        self._footer_widget.setVisible(len(self._page_modules) > 1)
        if not self._page_modules:
            self._page_stack.addWidget(self._empty_page)
            self._page_title.setText("Edge Island")
            self._page_icon.hide()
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
            blocker.unblock()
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
            host.setStyleSheet(self._theme.build_widget_stylesheet(mod.id))
            host.setWidget(view)
            view.setAutoFillBackground(False)
            self._page_populated.add(idx)

    def _on_dot_clicked(self, idx: int) -> None:
        cur = self._page_stack.currentIndex()
        if idx == cur or not (0 <= idx < len(self._page_modules)):
            return
        self._cancel_page_motion()
        direction = 1 if idx > cur else -1
        self._ensure_page_populated(idx)
        self._page_stack.slide_to(idx, direction)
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
                break
        self.set_state(IslandState.EXPANDED)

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
        self._collapse_timer.stop()
        if pin:
            self._pinned = True
            self._pin_grace_until = time.monotonic() + 0.35
        self._sync_header_icons()
        apply_tool_window_style(int(self.winId()), no_activate=not self._pinned)
        self.set_state(IslandState.EXPANDED)
        if self._pinned:
            self.raise_()
            self.activateWindow()
            self.setFocus()

    def _expand_current_activity(self) -> None:
        activity = self._activities.current
        if self._state == IslandState.COMPACT and activity:
            self.show_module_page(activity.source)
        else:
            self.set_state(IslandState.EXPANDED)

    def toggle_pin(self) -> None:
        self._pinned = not self._pinned
        self._sync_header_icons()
        apply_tool_window_style(int(self.winId()), no_activate=not self._pinned)
        if self._pinned:
            self._pin_grace_until = time.monotonic() + 0.35
            self._collapse_timer.stop()
            self._edge_exit_timer.stop()
            self._expand_current_activity()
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
                if self._activities.current:
                    self.set_state(IslandState.COMPACT)
                else:
                    self._snap_tucked_hidden()
        else:
            self._pinned = False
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
            self._pinned = False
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
        self._sync_header_icons()
        self._sync_content_visibility(new_state)
        self._resize_shell(new_state, collapsing=collapsing)
        if new_state == IslandState.COMPACT or self._pinned:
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
            self._sync_compact_layout()
            margins = 0 if self._compact_circle_active() else 12
            vertical = 0 if self._compact_circle_active() else 5
            self._body_layout.setContentsMargins(margins, vertical, margins, vertical)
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
                bar_height, spacing, margins = 18, 4, (14, 8, 14, 4)
            elif height < 254:
                bar_height, spacing, margins = 28, 4, (16, 6, 16, 6)
            else:
                bar_height, spacing, margins = 36, 8, (16, 12, 16, 10)
            self._dots_bar.setFixedHeight(bar_height)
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

    def _compact_circle_active(self) -> bool:
        return bool(
            self._compact_active_child is not None
            and self._compact_active_child.property("compactCircle") is True
        )

    def _sync_compact_layout(self) -> None:
        circle = self._compact_circle_active()
        margin = 0 if circle else 6
        self._compact_layout.setContentsMargins(margin, 0, margin, 0)
        self._compact_layout.setSpacing(0 if circle else 8)
        if self._state == IslandState.COMPACT:
            body_margin = 0 if circle else 12
            body_vertical = 0 if circle else 5
            self._body_layout.setContentsMargins(
                body_margin, body_vertical, body_margin, body_vertical
            )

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
        return QApplication.primaryScreen() or screens[0]

    def _sync_refresh_rate(self, screen: Optional[QScreen]) -> None:
        if screen is not None:
            refresh_hz = float(screen.refreshRate())
            self._animator.set_refresh_rate(refresh_hz)
            interval = refresh_interval_ms(refresh_hz)
            if self._page_motion_timer.interval() != interval:
                self._page_motion_timer.setInterval(interval)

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
        compact_circle = state == IslandState.COMPACT and self._compact_circle_active()
        notch = shape == "notch" and not compact_circle
        edge_pad = 0 if notch else self._EDGE_GAP

        sizes = self._config.get("sizes", default={})
        if state == IslandState.IDLE:
            w = float(sizes.get("idle_width", 164)) * scale
            h = float(sizes.get("idle_height", 32)) * scale
        elif state == IslandState.COMPACT:
            if compact_circle:
                w = h = 44.0 * scale
            else:
                w = float(sizes.get("compact_width", 290)) * scale
                h = float(sizes.get("compact_height", 42)) * scale
            if not compact_circle and self._compact_active_child is not None:
                hint = self._compact_active_child.property("compactWidthHint")
                if isinstance(hint, (int, float)) and hint > 0:
                    w = min(w, float(hint) * scale)
        else:
            w = float(sizes.get("expanded_width", 464)) * scale
            h = float(sizes.get("expanded_height", DEFAULT_CONFIG["sizes"]["expanded_height"])) * scale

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

        if compact_circle:
            base_r = min(w, h) / 2.0
        elif notch:
            base_r = float(sizes.get("notch_radius", 16)) * scale
        elif shape == "rounded-rect":
            base_r = min(10.0 * scale, float(sizes.get("corner_radius", DEFAULT_CONFIG["sizes"]["corner_radius"])) * scale)
        else:
            base_r = float(sizes.get("corner_radius", DEFAULT_CONFIG["sizes"]["corner_radius"])) * scale
        radius = min(base_r, w / 2.0, h / 2.0)
        return QRectF(x, y, w, h), radius

    def _tucked_geometry(
        self, _state: IslandState, screen: Optional[QScreen] = None, *, include_gap: bool = False
    ) -> tuple[QRectF, float]:
        screen = screen or self._target_screen()
        s_geom = screen.geometry() if screen else QRect(0, 0, 1920, 1080)
        dock_side = str(self._config.get("general", "dock_side", default="top"))
        el = self._config.get("edge_line", default={})
        length = float(el.get("length", 120))
        thick = float(el.get("thickness", 4))
        if include_gap:
            thick = max(thick, self._EDGE_GAP)
        line_off = float(el.get("offset", 0))
        # A fast pointer stops at the outermost screen pixel. Keep the
        # painted line there so reaching the edge doesn't cancel the reveal.
        if dock_side == "top":
            w = min(length, float(s_geom.width() - 32))
            h = thick
            x = s_geom.x() + (s_geom.width() - w) / 2.0 + line_off
            y = float(s_geom.y())
        elif dock_side == "bottom":
            w = min(length, float(s_geom.width() - 32))
            h = thick
            x = s_geom.x() + (s_geom.width() - w) / 2.0 + line_off
            y = float(s_geom.y() + s_geom.height()) - h
        elif dock_side == "left":
            w = thick
            h = min(length, float(s_geom.height() - 32))
            x = float(s_geom.x())
            y = s_geom.y() + (s_geom.height() - h) / 2.0 + line_off
        else:  # right
            w = thick
            h = min(length, float(s_geom.height() - 32))
            x = float(s_geom.x() + s_geom.width()) - w
            y = s_geom.y() + (s_geom.height() - h) / 2.0 + line_off

        radius = min(w, h) / 2.0
        return QRectF(x, y, w, h), radius

    def _edge_hit_rect_for_screen(self, screen: Optional[QScreen] = None) -> QRect:
        # Only a deliberately hidden line needs a wider, edge-flush target.
        if not self._config.get("edge_line", "hide_when_idle", default=False):
            bar, _ = self._tucked_geometry(IslandState.IDLE, screen)
            return bar.toAlignedRect()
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

    def ensure_edge_visible(self) -> None:
        """Recover the idle line if another topmost app has covered it."""
        if (
            not self._edge_tucked or not self.isVisible() or self._animator.is_running
            or self._paused or self._auto_hidden or self._manually_hidden or self._menu_open
            or self._config.get("edge_line", "hide_when_idle", default=False)
            or QGuiApplication.platformName() != "windows"
        ):
            return
        if restore_covered_edge(int(self.winId())):
            self._update_edge_hover(QCursor.pos())

    @staticmethod
    def _edge_line_path(rect: QRectF) -> QPainterPath:
        radius = min(rect.width(), rect.height()) / 2.0
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)
        return path

    def _on_edge_line(self, global_pos: QPoint) -> bool:
        if self._config.get("edge_line", "hide_when_idle", default=False):
            return self._edge_trigger_rect().contains(global_pos)
        bar, _ = self._tucked_geometry(IslandState.IDLE)
        # Test the pixel center so the last row and rounded ends match the paint.
        return self._edge_line_path(bar).contains(QPointF(global_pos) + QPointF(0.5, 0.5))

    def _update_edge_hover(self, global_pos: QPoint) -> None:
        on_line = self._on_edge_line(global_pos)
        self._set_hovered(on_line)
        if on_line:
            self._schedule_edge_reveal()
        else:
            self._edge_reveal_timer.stop()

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
            self._update_edge_hover(QCursor.pos())

    def _apply_tucked_hit_window(self, bar_rect: QRectF, screen: Optional[QScreen] = None) -> None:
        hit_rect = self._edge_hit_rect_for_screen(screen)
        # Keep the privacy dots on-screen and outside the hover target.
        if (self._cam_active or self._mic_active) and not self._config.get("edge_line", "hide_when_idle", default=False):
            side = self._config.get("general", "dock_side", default="top")
            if side in ("left", "right"):
                hit_rect.adjust(-3 if side == "right" else 0, 0, 3 if side == "left" else 0, 20)
            else:
                hit_rect.adjust(0, -3 if side == "bottom" else 0, 20, 3 if side == "top" else 0)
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
        choice = str(el.get("color", DEFAULT_CONFIG["edge_line"]["color"])).strip()
        low = choice.lower()
        if low == "white":
            self._edge_line_color = qcolor_from_hex(THEME_COLORS["edge_line_light"])
            return
        if low == "black":
            self._edge_line_color = QColor(Qt.GlobalColor.black)
            return
        if low != "auto":
            parsed = QColor(choice)
            if parsed.isValid():
                self._edge_line_color = parsed
                return

        # "auto": sample pixels immediately beside the edge line
        screen = self._target_screen()
        if screen is None:
            self._edge_line_color = qcolor_from_hex(THEME_COLORS["edge_line_light"])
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
            self._edge_line_color = (
                qcolor_from_hex(THEME_COLORS["edge_line_dark"])
                if mean_lum > 0.5
                else qcolor_from_hex(THEME_COLORS["edge_line_light"])
            )
        except Exception:
            self._edge_line_color = qcolor_from_hex(THEME_COLORS["edge_line_light"])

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
        return self.isVisible() and not self._edge_tucked and self._over_panel(self.mapFromGlobal(QCursor.pos()))

    def _over_panel(self, pos: QPoint) -> bool:
        if self._point_in_pill(pos):
            return True
        global_pos = self.mapToGlobal(pos)
        point = QPointF(global_pos) + QPointF(0.5, 0.5)
        # A fast pointer can reach a tab before the opening animation gets there.
        if self._animator.is_running and self._panel_target.contains(point):
            return True
        # Cover the gap from the trigger to the open panel only along the line.
        if self._config.get("edge_line", "hide_when_idle", default=False):
            return self._edge_trigger_rect().contains(global_pos)
        bar, _ = self._tucked_geometry(IslandState.IDLE, include_gap=True)
        return bar.contains(point)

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

    def _on_edge_reveal_timeout(self) -> None:
        if not self._edge_tucked or self._paused or self._auto_hidden or self._manually_hidden:
            return
        if not self._on_edge_line(QCursor.pos()):
            self._set_hovered(False)
            return
        if self._activities.current:
            target = IslandState.COMPACT
        elif self._config.get("behavior", "hover_expand", default=True):
            target = IslandState.EXPANDED
        else:
            target = IslandState.IDLE
        self._reveal_from_edge(target)
        self._watch_for_exit()

    def _watch_for_exit(self) -> None:
        if (
            not self._edge_tucked and not self._pinned and not self._menu_open
            and self._state in (IslandState.EXPANDED, IslandState.IDLE)
            and not self._edge_exit_timer.isActive()
        ):
            self._edge_exit_timer.start()

    def _check_edge_exit(self) -> None:
        # A child widget can miss the final leave event even after the opening
        # animation has settled. Only watch while the panel can auto-collapse.
        if (
            self._pinned or self._menu_open or self._edge_tucked or not self.isVisible()
            or self._state == IslandState.COMPACT
        ):
            self._edge_exit_timer.stop()
            return
        if not self._is_cursor_interacting():
            self._hover_timer.stop()
            self._set_hovered(False)
            self._collapse_after_leave()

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

    def paintEvent(self, _event: QPaintEvent) -> None:
        if self._pill_rect.isEmpty():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = self._pill_rect
        r = self._corner_radius
        dock_side = str(self._config.get("general", "dock_side", default="top"))
        notch = self._is_notch()

        # Keep pixels outside a visible blade transparent to pointer input.
        if self._edge_tucked and not self._animator.is_running:
            if self._config.get("edge_line", "hide_when_idle", default=False):
                painter.fillRect(self.rect(), qcolor_from_hex(THEME_COLORS["transparent_hit"]))
            else:
                line_path = self._edge_line_path(rect)
                painter.setPen(Qt.PenStyle.NoPen)
                c = QColor(self._edge_line_color)
                if c != QColor(Qt.GlobalColor.black):
                    c.setAlphaF(0.95 if self._hovered else 0.85)
                painter.fillPath(line_path, c)
            self._paint_privacy_dots(painter, rect, tucked=True, dock_side=dock_side)
            return

        path = self._build_shell_path(rect, r, dock_side, notch)
        opacity = float(self._theme.data.get("opacity", 0.96))
        bg = self._theme.color("background", opacity)
        if self._shell_tint is not None and self._state == IslandState.EXPANDED:
            bg = blend_color(bg, self._shell_tint, 0.06)
            bg.setAlphaF(opacity)
        painter.fillPath(path, bg)
        if not self._content_snapshot.isNull():
            painter.save()
            painter.setClipPath(path)
            fraction = max(0.0, min(1.0, (self._content_fraction() - 0.55) / 0.44))
            painter.setOpacity(fraction * fraction * (3.0 - 2.0 * fraction))
            center = rect.center()
            size = self._content_snapshot.deviceIndependentSize()
            painter.drawPixmap(round(center.x() - size.width() / 2), round(center.y() - size.height() / 2), self._content_snapshot)
            painter.restore()

        if self._pressed:
            painter.save()
            painter.setClipPath(path)
            painter.fillRect(rect, self._theme.color("accent", 0.15))
            painter.restore()
        elif self._hovered and self._state != IslandState.EXPANDED:
            painter.save()
            painter.setClipPath(path)
            hover_tint = self._theme.color("accent", 0.08)
            painter.fillRect(rect, hover_tint)
            painter.restore()

        self._paint_privacy_dots(painter, rect, tucked=False, dock_side=dock_side)

    def set_privacy_indicators(self, cam_active: bool, mic_active: bool) -> None:
        if (cam_active, mic_active) != (self._cam_active, self._mic_active):
            self._cam_active = cam_active
            self._mic_active = mic_active
            if self._edge_tucked and not self._animator.is_running:
                bar, _ = self._tucked_geometry(IslandState.IDLE)
                self._apply_tucked_hit_window(bar)
            self.update()

    def _paint_privacy_dots(
        self, painter: QPainter, rect: QRectF, tucked: bool, dock_side: str
    ) -> None:
        dots: list[QColor] = []
        if self._cam_active:
            dots.append(QColor(THEME_COLORS["text_primary"]))
        if self._mic_active:
            dots.append(QColor(THEME_COLORS["text_primary"]))
        if not dots:
            return
        painter.setPen(Qt.PenStyle.NoPen)
        d = 5.0 if tucked else 6.0
        gap = 4.0
        if tucked and dock_side in ("left", "right"):
            cy = rect.bottom() + 6.0
            cx = max(d / 2, min(self.width() - d / 2, rect.center().x()))
            for i, col in enumerate(dots):
                painter.setBrush(col)
                painter.drawEllipse(QRectF(cx - d / 2.0, cy + i * (d + gap), d, d))
        elif tucked:
            cx = rect.right() + 6.0
            cy = max(d / 2, min(self.height() - d / 2, rect.center().y()))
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
        if self._edge_tucked and not self._point_in_pill(event.position().toPoint()):
            return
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

    def _is_notch(self) -> bool:
        return self._config.get("appearance", "shape", default="pill") == "notch" and not (
            self._state == IslandState.COMPACT and self._compact_circle_active()
        )

    def _point_in_pill(self, pos: QPoint) -> bool:
        if self._edge_tucked:
            return self._on_edge_line(self.mapToGlobal(pos))
        point = QPointF(pos) + QPointF(0.5, 0.5)
        if not self._pill_rect.contains(point):
            return False
        side = self._config.get("general", "dock_side", default="top")
        return self._build_shell_path(self._pill_rect, self._corner_radius, side, self._is_notch()).contains(point)

    def _set_hovered(self, hovered: bool) -> None:
        if hovered != self._hovered:
            self._hovered = hovered
            self._bus.emit("island_hover_changed", hovered)
            self.update()

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        if self._edge_tucked:
            self._update_edge_hover(event.globalPosition().toPoint())
            return
        self._update_panel_hover(event.position().toPoint())

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        super().mouseMoveEvent(event)
        if self._edge_tucked:
            self._update_edge_hover(event.globalPosition().toPoint())
            return
        if self._drag_start_x is not None and self._state == IslandState.EXPANDED:
            dx = int(event.position().x()) - self._drag_start_x
            if abs(dx) > 48:
                self._drag_moved = True
                self.step_page(-1 if dx > 0 else 1)
                self._drag_start_x = int(event.position().x())
            return

        self._update_panel_hover(event.position().toPoint())

    def _update_panel_hover(self, pos: QPoint) -> None:
        inside = self._over_panel(pos)
        self._set_hovered(inside)
        if inside:
            self._collapse_timer.stop()
            self._watch_for_exit()
            self._schedule_hover_expand()
        else:
            self._hover_timer.stop()
            if self._state in (IslandState.EXPANDED, IslandState.IDLE):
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
        if not self._point_in_pill(pos):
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
            if not self._over_panel(event.position().toPoint()):
                self._collapse_after_leave()
            elif not was_drag and self._state == IslandState.EXPANDED:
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
                self._start_page_motion(now)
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
            smoothing = float(self._config.get("behavior", "scroll_smoothing", default=0.35))
            page_span = max(180.0, float(self._page_stack.width()) * (0.72 + 0.22 * smoothing))
            delta_pages = scroll_delta / page_span if has_pixels else scroll_delta / 120.0
            self._page_motion.touch_delta(delta_pages, now, bool(self._config.get("behavior", "scroll_wrap", default=True)))
            self._start_page_motion(now)
            self._log_page_input(dx, dy, px, py, phase_name, "touch-update")
            return True

        if phase_name == "end":
            if not self._page_motion.gesture_active:
                return False
            self._page_motion.settle_touch(
                now,
                float(self._config.get("behavior", "snap_strength", default=0.5)),
                bool(self._config.get("behavior", "scroll_wrap", default=True)),
            )
            self._start_page_motion(now)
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
        if self._wheel_accum * primary < 0:
            self._wheel_accum = 0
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
            self._start_page_motion(now)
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

    def _start_page_motion(self, now: float) -> None:
        # Do not restart a running timer. Input can arrive faster than the display.
        if not self._page_motion_timer.isActive():
            self._sync_refresh_rate(self._target_screen())
            self._page_stack.clear_motion_frame()
            self._page_motion_last_tick = now
            self._page_motion_timer.start()
        if not self._page_motion.gesture_active and self._effective_page_transition() == "none":
            self._advance_page_motion()

    def _cancel_page_motion(self) -> None:
        if not hasattr(self, "_page_motion_timer"):
            return
        self._page_motion_timer.stop()
        self._wheel_accum = 0
        self._was_at_scroll_end = False
        current = max(0, self._page_stack.currentIndex())
        self._page_motion.set_pages(max(1, len(self._page_modules)), current)
        self._page_stack.finish_motion(current)
        self._dots_bar.set_position(float(current))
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

        if not self._page_motion.gesture_active and self._page_motion.is_animating:
            if bool(self._config.get("debug", "frame_stats", default=False)):
                self._page_frame_times.append(dt * 1000.0)
            smoothing = max(0.0, min(1.0, float(self._config.get("behavior", "scroll_smoothing", default=0.35))))
            # Keep the spring close to critical damping for a quick settle
            # without the overshoot that makes page scrolling feel loose.
            frequency = 42.0 - 14.0 * smoothing
            stiffness = frequency ** 2
            damping = 2.0 * frequency
            anim_cfg = self._config.get("animation", default={})
            speed = max(0.5, min(2.0, float(anim_cfg.get("speed", 1.0))))
            self._page_motion.step(dt * speed, stiffness, damping)

        if self._page_motion.gesture_active or self._page_motion.is_animating:
            if self._effective_page_transition() != "none":
                self._update_page_motion_overlay()
            return

        target_page = self._page_motion.normalize_position(wrap)
        previous = self._page_stack.currentIndex()
        self._ensure_page_populated(target_page)
        self._page_stack.finish_motion(target_page)
        self._dots_bar.set_position(float(target_page))
        self._page_motion_pair = None
        self._page_motion_timer.stop()
        if target_page != previous:
            self._was_at_scroll_end = False
            self._bus.emit("island_interacted", "page_step")
        self._log_page_frame_stats()

    def _update_page_motion_overlay(self) -> None:
        count = len(self._page_modules)
        if count <= 1:
            return
        position = self._page_motion.position
        self._dots_bar.set_position(position)
        # Reuse the same pair of images when a finger reverses mid-swipe.
        old_raw = math.floor(position)
        if not bool(self._config.get("behavior", "scroll_wrap", default=True)):
            old_raw = max(0, min(count - 2, old_raw))
        progress = position - old_raw
        old_idx, new_idx = old_raw % count, (old_raw + 1) % count

        for idx in (old_idx, new_idx):
            self._ensure_page_populated(idx)
        old_widget = self._page_stack.widget(old_idx)
        new_widget = self._page_stack.widget(new_idx)
        if old_widget is None or new_widget is None:
            return
        pair = (old_idx, new_idx)
        if pair != self._page_motion_pair:
            size = self._page_stack.size()
            old_widget.resize(size)
            new_widget.resize(size)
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
            1,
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
        if self._state == IslandState.EXPANDED and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            if event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
                backward = event.key() == Qt.Key.Key_Backtab or event.modifiers() & Qt.KeyboardModifier.ShiftModifier
                self.step_page(-1 if backward else 1)
                event.accept()
                return
            if Qt.Key.Key_1 <= event.key() <= Qt.Key.Key_9:
                index = event.key() - Qt.Key.Key_1
                if index < len(self._page_modules):
                    self._on_dot_clicked(index)
                    event.accept()
                    return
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
        if self._is_cursor_interacting():
            self._watch_for_exit()
        elif not self._edge_tucked:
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
        if self._auto_hidden or self._paused or self._manually_hidden or self._edge_tucked:
            return
        gpos = self.cursor().pos()
        local = self.mapFromGlobal(gpos)
        if self._over_panel(local):
            self._expand_current_activity()

    def _collapse_after_leave(self) -> None:
        if self._pinned or self._menu_open or self._edge_tucked or self._collapse_timer.isActive():
            return
        self._edge_exit_timer.stop()
        delay = int(self._config.get(
            "edge_line", "collapse_delay_ms", default=DEFAULT_CONFIG["edge_line"]["collapse_delay_ms"]
        ))
        self._collapse_timer.start(delay)

    def _on_collapse_timeout(self) -> None:
        if self._pinned or self._menu_open or self._edge_tucked:
            return
        if self._is_cursor_interacting():
            self._watch_for_exit()
            return
        if self._activities.current:
            self.set_state(IslandState.COMPACT)
        else:
            self._tuck_to_edge()

    def _on_activity_changed(self, activity: Optional[Activity]) -> None:
        # A timer tick or media position update can reuse the mounted view.
        if activity and self._compact_active_child is not None and activity.compact_widget is self._compact_active_child:
            return
        # Clear old compact child
        if self._compact_active_child is not None:
            self._compact_layout.removeWidget(self._compact_active_child)
            self._compact_active_child.hide()
            self._compact_active_child = None
            self._sync_compact_layout()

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
            self._sync_compact_layout()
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
            self._sync_page_icon()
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
            if self._compact_circle_active():
                self._mascot_widget.hide()
                return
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

    def _effective_page_transition(self) -> str:
        anim = self._config.get("animation", default={})
        mode = str(anim.get("page_transition", "shared_axis_y"))
        if self._reduce_motion():
            return "none"
        return mode if mode in ("shared_axis_y", "slide_fade", "slide", "fade", "none") else "shared_axis_y"

    def _configure_page_transitions(self) -> None:
        anim = self._config.get("animation", default={})
        speed = max(0.5, min(2.0, float(anim.get("speed", 1.0))))
        duration = max(110, min(220, round(155 / speed)))
        self._page_stack.configure_transition(self._effective_page_transition(), duration)

    def _refresh_tab_colors(self) -> None:
        self._page_tints = [qcolor_from_hex(self._theme.page_accents(mod.id)[0]) for mod in self._page_modules]
        self._dots_bar.set_tabs([
            (_PAGE_ICONS.get(mod.id, "grid"), color)
            for mod, color in zip(self._page_modules, self._page_tints)
        ])
        self._blend_page_colors(float(max(0, self._page_stack.currentIndex())))

    def _blend_page_colors(self, position: float) -> None:
        if not self._page_tints or self._theme.current_name != "prism":
            self._shell_tint = None
            return
        left = math.floor(position)
        before = self._page_tints[left % len(self._page_tints)]
        after = self._page_tints[(left + 1) % len(self._page_tints)]
        fraction = position - left
        self._shell_tint = blend_color(before, after, fraction)
        self.update()

    def _sync_page_icon(self) -> None:
        index = self._page_stack.currentIndex()
        if 0 <= index < len(self._page_modules):
            icon = _PAGE_ICONS.get(self._page_modules[index].id, "grid")
            color = self._page_tints[index]
            self._page_icon.setPixmap(make_pixmap(icon, color, 18))
            self._page_icon.setStyleSheet(
                f"background: rgba({color.red()}, {color.green()}, {color.blue()}, 34); border-radius: 9px;"
            )
            self._page_icon.show()
        else:
            self._page_icon.hide()

    def _sync_header_icons(self) -> None:
        fg = str(self._theme.data.get("text_primary", THEME_COLORS["text_primary"]))
        pin_color = self._theme.color("danger") if self._pinned else fg
        self._pin_btn.setChecked(self._pinned)
        self._pin_btn.setToolTip("Unpin" if self._pinned else "Pin open")
        self._pin_btn.setAccessibleName(self._pin_btn.toolTip())
        self._pin_btn.setIcon(make_icon("pin_filled" if self._pinned else "pin", pin_color, 18))
        self._settings_btn.setIcon(make_icon("settings", fg, 17))

    def _apply_theme(self) -> None:
        self.setStyleSheet(self._theme.build_widget_stylesheet())
        for idx in self._page_populated:
            self._page_hosts[idx].setStyleSheet(self._theme.build_widget_stylesheet(self._page_modules[idx].id))
        self._refresh_tab_colors()
        self._sync_page_icon()
        neutral = self._theme.data.get("text_secondary", THEME_COLORS["text_secondary"])
        self._idle_dot.setStyleSheet(
            f"background-color: {neutral}; border-radius: 4px;"
        )
        self._dots_bar.set_colors(
            self._theme.color("accent"),
            self._theme.color("text_secondary"),
        )
        self._sync_header_icons()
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
