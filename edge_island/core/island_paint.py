"""Island surface, edge contrast and privacy indicators."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPaintEvent

from edge_island.core.config import DEFAULT_CONFIG
from edge_island.core.island_layout import IslandState
from edge_island.core.logger import get_logger
from edge_island.core.theme import THEME_COLORS, qcolor_from_hex

log = get_logger("island_paint")


class IslandPaintMixin:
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
            log.debug("Could not sample the screen for edge contrast", exc_info=True)
            self._edge_line_color = qcolor_from_hex(THEME_COLORS["edge_line_light"])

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
