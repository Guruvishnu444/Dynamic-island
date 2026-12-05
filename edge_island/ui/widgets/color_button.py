"""Color picker button and live island preview widget."""

from __future__ import annotations

from typing import Any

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

from edge_island.core.theme import contrast_text_for, qcolor_from_hex, qt_css_color


class ColorSwatchButton(QPushButton):
    """Button displaying a color swatch that opens QColorDialog on click."""

    color_changed = Signal(str)

    def __init__(
        self,
        hex_color: str,
        border_hex: str,
        focus_hex: str,
        tooltip: str = "Click to choose color",
        parent: QWidget | None = None,
        allow_alpha: bool = False,
    ) -> None:
        super().__init__(parent)
        self._allow_alpha = allow_alpha
        self._hex = self._normalized_color(hex_color)
        self._border = border_hex
        self._focus = focus_hex
        self.setFixedSize(84, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(tooltip)
        self.clicked.connect(self._pick)
        self._update_style()

    @property
    def hex_color(self) -> str:
        return self._hex

    def set_hex_color(self, hex_color: str) -> None:
        self._hex = self._normalized_color(hex_color)
        self._update_style()

    def _normalized_color(self, value: str) -> str:
        color = qcolor_from_hex(value)
        if self._allow_alpha:
            return f"#{color.red():02X}{color.green():02X}{color.blue():02X}{color.alpha():02X}"
        return color.name().upper()

    def set_chrome_colors(self, border_hex: str, focus_hex: str) -> None:
        self._border = border_hex
        self._focus = focus_hex
        self._update_style()

    def _update_style(self) -> None:
        fg = contrast_text_for(self._hex)
        self.setText(self._hex.upper())
        swatch = qt_css_color(self._hex)
        self.setStyleSheet(
            f"""
            QPushButton {{
                background-color: {swatch};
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
        options = QColorDialog.ColorDialogOption.ShowAlphaChannel if self._allow_alpha else QColorDialog.ColorDialogOption(0)
        chosen = QColorDialog.getColor(QColor(self._hex), self, "Select Color", options=options)
        if chosen.isValid():
            self._hex = self._normalized_color(
                f"#{chosen.red():02X}{chosen.green():02X}{chosen.blue():02X}{chosen.alpha():02X}"
                if self._allow_alpha
                else chosen.name().upper()
            )
            self._update_style()
            self.color_changed.emit(self._hex)


class PillPreviewWidget(QWidget):
    """Live miniature preview of the Edge Island pill appearance."""

    def __init__(self, theme_tokens: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(82)
        self._bg = str(theme_tokens["background"])
        self._border = str(theme_tokens["border"])
        self._accent = str(theme_tokens["accent"])
        self._text = str(theme_tokens["text_primary"])
        self._text_muted = str(theme_tokens["text_secondary"])
        self._frame_top = str(theme_tokens["background_alt"])
        self._frame_bottom = str(theme_tokens["surface"])
        self._frame_border = str(theme_tokens["border"])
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
        accent_glow: str,
        text_muted: str | None = None,
        border_enabled: bool = True,
        glow_enabled: bool = False,
        frame_top: str | None = None,
        frame_bottom: str | None = None,
        frame_border: str | None = None,
    ) -> None:
        self._bg = bg
        self._border = border
        self._accent = accent
        self._text = text
        self._text_muted = text_muted or text
        self._radius = radius
        self._notch = notch
        self._accent_glow = accent_glow
        self._border_enabled = border_enabled
        self._glow_enabled = glow_enabled
        self._frame_top = frame_top or bg
        self._frame_bottom = frame_bottom or bg
        self._frame_border = frame_border or border
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        backdrop_rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        bg_grad = QLinearGradient(backdrop_rect.topLeft(), backdrop_rect.bottomRight())
        bg_grad.setColorAt(0.0, QColor(self._frame_top))
        bg_grad.setColorAt(1.0, QColor(self._frame_bottom))

        backdrop_path = QPainterPath()
        backdrop_path.addRoundedRect(backdrop_rect, 12.0, 12.0)
        p.fillPath(backdrop_path, bg_grad)
        p.setPen(QPen(QColor(self._frame_border), 1.0))
        p.drawPath(backdrop_path)

        w = min(252.0, float(self.width()) - 40.0)
        h = 38.0
        x = (self.width() - w) / 2.0
        y = 1.0 if self._notch else (self.height() - h) / 2.0
        r = min(float(self._radius), h / 2.0)
        pill_rect = QRectF(x, y, w, h)

        path = self._pill_path(pill_rect, r, self._notch)
        p.setPen(Qt.PenStyle.NoPen)
        p.fillPath(path, QColor(self._bg))

        if self._glow_enabled:
            glow = qcolor_from_hex(self._accent_glow)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(glow, 3.0))
            p.drawPath(path)
        if self._border_enabled:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(self._border), 1.0))
            p.drawPath(path)

        # Indicator dot
        p.setPen(Qt.PenStyle.NoPen)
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
