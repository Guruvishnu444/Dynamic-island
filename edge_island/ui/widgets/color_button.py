"""Color picker button and live island preview widget."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
)
from PySide6.QtWidgets import QColorDialog, QPushButton, QWidget

from edge_island.core.theme import contrast_text_for, relative_luminance


class ColorSwatchButton(QPushButton):
    """Button displaying a color swatch that opens QColorDialog on click."""

    color_changed = Signal(str)

    def __init__(
        self,
        hex_color: str = "#5B8CFF",
        tooltip: str = "Click to choose color",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._hex = hex_color
        self._border = "#4A5568"
        self._focus = "#5B8CFF"
        self.setFixedSize(84, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(tooltip)
        self.clicked.connect(self._pick)
        self._update_style()

    @property
    def hex_color(self) -> str:
        return self._hex

    def set_hex_color(self, hex_color: str) -> None:
        self._hex = hex_color
        self._update_style()

    def set_chrome_colors(self, border_hex: str, focus_hex: str) -> None:
        self._border = border_hex
        self._focus = focus_hex
        self._update_style()

    def _update_style(self) -> None:
        fg = contrast_text_for(self._hex)
        self.setText(self._hex.upper())
        self.setStyleSheet(
            f"""
            QPushButton {{
                background-color: {self._hex};
                color: {fg};
                border: 1.5px solid {self._border};
                border-radius: 7px;
                font-size: 11px;
                font-weight: 600;
                padding: 2px 6px;
            }}
            QPushButton:hover {{
                border: 1.5px solid {self._focus};
            }}
            QPushButton:focus {{
                border: 2px solid {self._focus};
            }}
            """
        )

    def _pick(self) -> None:
        chosen = QColorDialog.getColor(QColor(self._hex), self, "Select Color")
        if chosen.isValid():
            self._hex = chosen.name().upper()
            self._update_style()
            self.color_changed.emit(self._hex)


class PillPreviewWidget(QWidget):
    """Live miniature preview of the Edge Island pill appearance."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(82)
        self._bg = "#0E1015"
        self._bg_alt = "#171B24"
        self._border = "#30374A"
        self._accent = "#5B8CFF"
        self._text = "#F4F6FB"
        self._text_muted = "#9BA5BB"
        self._glow = "#5B8CFF"
        self._glow_enabled = True
        self._radius = 18
        self._notch = False

    def set_preview(
        self,
        bg: str,
        border: str,
        accent: str,
        text: str,
        radius: int,
        notch: bool,
        glow: str | None = None,
        bg_alt: str | None = None,
        text_muted: str | None = None,
        glow_enabled: bool = True,
    ) -> None:
        self._bg = bg
        self._bg_alt = bg_alt or bg
        self._border = border
        self._accent = accent
        self._text = text
        self._text_muted = text_muted or text
        self._glow = glow or accent
        self._glow_enabled = glow_enabled
        self._radius = radius
        self._notch = notch
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # Rounded backdrop contrasting naturally with light or dark pills
        is_light_pill = relative_luminance(self._bg) > 0.45
        backdrop_rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        bg_grad = QLinearGradient(backdrop_rect.topLeft(), backdrop_rect.bottomRight())
        if is_light_pill:
            bg_grad.setColorAt(0.0, QColor("#C9D4E4"))
            bg_grad.setColorAt(1.0, QColor("#DCE4F0"))
            frame_border = QColor("#B4C0D2")
        else:
            bg_grad.setColorAt(0.0, QColor("#121621"))
            bg_grad.setColorAt(1.0, QColor("#1C2232"))
            frame_border = QColor("#293246")

        backdrop_path = QPainterPath()
        backdrop_path.addRoundedRect(backdrop_rect, 12.0, 12.0)
        p.fillPath(backdrop_path, bg_grad)
        p.setPen(QPen(frame_border, 1.0))
        p.drawPath(backdrop_path)

        w = min(252.0, float(self.width()) - 40.0)
        h = 38.0
        x = (self.width() - w) / 2.0
        y = 1.0 if self._notch else (self.height() - h) / 2.0
        r = min(float(self._radius), h / 2.0)
        pill_rect = QRectF(x, y, w, h)

        # Layered shadow + optional ambient glow
        for step, alpha in ((3, 18), (2, 26), (1, 34)):
            spread = step * 2.5
            sh_rect = pill_rect.adjusted(-spread, -spread + 1.5, spread, spread + 2.5)
            sh_path = self._pill_path(sh_rect, r + spread * 0.5, self._notch)
            if self._glow_enabled and step <= 2:
                c = QColor(self._glow)
                c.setAlpha(alpha)
            else:
                c = QColor(0, 0, 0, alpha)
            p.fillPath(sh_path, c)

        path = self._pill_path(pill_rect, r, self._notch)
        fill_grad = QLinearGradient(pill_rect.topLeft(), pill_rect.bottomRight())
        fill_grad.setColorAt(0.0, QColor(self._bg))
        fill_grad.setColorAt(1.0, QColor(self._bg_alt))
        p.fillPath(path, fill_grad)

        # Inner specular rim
        p.save()
        p.setClipPath(path)
        rim = QColor(255, 255, 255, 130 if is_light_pill else 26)
        p.setPen(QPen(rim, 1.0))
        p.drawPath(self._pill_path(pill_rect.adjusted(1.0, 1.0, -1.0, -1.0), max(2.0, r - 1.0), self._notch))
        p.restore()

        p.setPen(QPen(QColor(self._border), 1.2))
        p.drawPath(path)

        # Indicator dot
        p.setPen(Qt.PenStyle.NoPen)
        dot_halo = QColor(self._accent)
        dot_halo.setAlpha(60)
        p.setBrush(dot_halo)
        p.drawEllipse(QRectF(x + 12.0, y + h / 2.0 - 6.0, 12.0, 12.0))
        p.setBrush(QColor(self._accent))
        p.drawEllipse(QRectF(x + 14.0, y + h / 2.0 - 4.0, 8.0, 8.0))

        # Preview text & mode label
        title_font = QFont(self.font())
        title_font.setWeight(QFont.Weight.DemiBold)
        p.setFont(title_font)
        p.setPen(QColor(self._text))
        p.drawText(
            QRectF(x + 30.0, y, w - 88.0, h),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            "Edge Island",
        )

        mode_font = QFont(self.font())
        mode_font.setPointSize(max(8, mode_font.pointSize() - 1))
        p.setFont(mode_font)
        p.setPen(QColor(self._text_muted))
        p.drawText(
            QRectF(x + w - 58.0, y, 44.0, h),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
            "Notch" if self._notch else "Pill",
        )

    @staticmethod
    def _pill_path(rect: QRectF, r: float, notch: bool) -> QPainterPath:
        path = QPainterPath()
        if not notch:
            path.addRoundedRect(rect, r, r)
            return path
        x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
        r = min(r, w / 2.0, h / 2.0)
        path.moveTo(x, y)
        path.lineTo(x + w, y)
        path.lineTo(x + w, y + h - r)
        path.quadTo(x + w, y + h, x + w - r, y + h)
        path.lineTo(x + r, y + h)
        path.quadTo(x, y + h, x, y + h - r)
        path.closeSubpath()
        return path
