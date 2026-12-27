"""Screen selection, panel geometry and edge hit testing."""

from __future__ import annotations

from enum import Enum
from typing import Optional

from PySide6.QtCore import (
    QAbstractNativeEventFilter,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QCursor, QGuiApplication, QPainter, QPainterPath, QPaintEvent, QScreen
from PySide6.QtWidgets import QApplication, QWidget

from edge_island.core.animator import refresh_interval_ms
from edge_island.core.config import DEFAULT_CONFIG
from edge_island.core.logger import get_logger
from edge_island.core.theme import THEME_COLORS, qcolor_from_hex
from edge_island.core.winutil import apply_tool_window_style, restore_covered_edge

log = get_logger("island_layout")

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
                    # Let Windows finish changing the display before sampling the edge.
                    QTimer.singleShot(150, self._on_change)
            except Exception:
                log.debug("Could not read a native display change message", exc_info=True)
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


class IslandState(str, Enum):
    HIDDEN = "hidden"
    IDLE = "idle"
    COMPACT = "compact"
    EXPANDED = "expanded"


class IslandLayoutMixin:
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
        notch = shape == "notch"
        edge_pad = 0 if notch else self._EDGE_GAP

        sizes = self._config.get("sizes", default={})
        if state == IslandState.IDLE:
            w = float(sizes.get("idle_width", 164)) * scale
            h = float(sizes.get("idle_height", 32)) * scale
        elif state == IslandState.COMPACT:
            w = float(sizes.get("compact_width", 290)) * scale
            h = float(sizes.get("compact_height", 42)) * scale
            if self._compact_active_child is not None:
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

        if notch:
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
        return self._config.get("appearance", "shape", default="pill") == "notch"

    def _point_in_pill(self, pos: QPoint) -> bool:
        if self._edge_tucked:
            return self._on_edge_line(self.mapToGlobal(pos))
        point = QPointF(pos) + QPointF(0.5, 0.5)
        if not self._pill_rect.contains(point):
            return False
        side = self._config.get("general", "dock_side", default="top")
        return self._build_shell_path(self._pill_rect, self._corner_radius, side, self._is_notch()).contains(point)
