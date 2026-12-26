"""Lightweight cached monochrome vector icons drawn with QPainter (no emojis, DPI-sharp)."""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

_PIXMAP_CACHE: dict[tuple[str, str, int], QPixmap] = {}


def make_pixmap(name: str, color: str | QColor, size: int = 16) -> QPixmap:
    """Render a crisp 2x-supersampled monochrome vector icon pixmap."""
    c = QColor(color)
    key = (name, c.name(QColor.NameFormat.HexArgb), size)
    cached = _PIXMAP_CACHE.get(key)
    if cached is not None:
        return cached

    dpr = 2.0
    px = int(size * dpr)
    pix = QPixmap(px, px)
    pix.fill(Qt.GlobalColor.transparent)
    pix.setDevicePixelRatio(dpr)

    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    s = float(size)
    pen = QPen(c, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    if name == "island":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        p.drawRoundedRect(QRectF(0, s * .16, s, s * .68), s * .34, s * .34)
        p.setBrush(QColor("#121212"))
        for i, length in enumerate((.18, .40, .27)):
            p.drawRoundedRect(QRectF(s * (.28 + i * .17), s * (.5 - length / 2),
                                     s * .1, s * length), s * .05, s * .05)
    elif name == "chevron_left":
        p.drawPolyline([QPointF(s * 0.62, s * 0.24), QPointF(s * 0.34, s * 0.50), QPointF(s * 0.62, s * 0.76)])
    elif name == "chevron_right":
        p.drawPolyline([QPointF(s * 0.38, s * 0.24), QPointF(s * 0.66, s * 0.50), QPointF(s * 0.38, s * 0.76)])
    elif name == "close":
        p.drawLine(QPointF(s * 0.28, s * 0.28), QPointF(s * 0.72, s * 0.72))
        p.drawLine(QPointF(s * 0.72, s * 0.28), QPointF(s * 0.28, s * 0.72))
    elif name in ("pin", "pin_filled"):
        p.save()
        p.translate(s * 0.5, s * 0.5)
        p.rotate(45.0)
        if name == "pin_filled":
            p.setBrush(c)
        p.drawRoundedRect(QRectF(-s * 0.14, -s * 0.28, s * 0.28, s * 0.24), 1.2, 1.2)
        p.drawLine(QPointF(-s * 0.20, -s * 0.04), QPointF(s * 0.20, -s * 0.04))
        p.drawLine(QPointF(0.0, -s * 0.04), QPointF(0.0, s * 0.28))
        p.restore()
    elif name == "settings":
        cx, cy = s * 0.5, s * 0.5
        p.drawEllipse(QPointF(cx, cy), s * 0.14, s * 0.14)
        p.drawEllipse(QPointF(cx, cy), s * 0.28, s * 0.28)
        for i in range(8):
            ang = i * (math.pi / 4.0)
            p.drawLine(
                QPointF(cx + math.cos(ang) * s * 0.28, cy + math.sin(ang) * s * 0.28),
                QPointF(cx + math.cos(ang) * s * 0.38, cy + math.sin(ang) * s * 0.38),
            )
    elif name == "play":
        p.setBrush(c)
        p.setPen(Qt.PenStyle.NoPen)
        path = QPainterPath()
        path.moveTo(s * 0.30, s * 0.20)
        path.lineTo(s * 0.78, s * 0.50)
        path.lineTo(s * 0.30, s * 0.80)
        path.closeSubpath()
        p.drawPath(path)
    elif name == "pause":
        p.setBrush(c)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(s * 0.26, s * 0.22, s * 0.16, s * 0.56), 1.2, 1.2)
        p.drawRoundedRect(QRectF(s * 0.58, s * 0.22, s * 0.16, s * 0.56), 1.2, 1.2)
    elif name == "prev":
        p.setBrush(c)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(s * 0.20, s * 0.24, s * 0.11, s * 0.52), 1.0, 1.0)
        path = QPainterPath()
        path.moveTo(s * 0.78, s * 0.24)
        path.lineTo(s * 0.36, s * 0.50)
        path.lineTo(s * 0.78, s * 0.76)
        path.closeSubpath()
        p.drawPath(path)
    elif name == "next":
        p.setBrush(c)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(s * 0.69, s * 0.24, s * 0.11, s * 0.52), 1.0, 1.0)
        path = QPainterPath()
        path.moveTo(s * 0.22, s * 0.24)
        path.lineTo(s * 0.64, s * 0.50)
        path.lineTo(s * 0.22, s * 0.76)
        path.closeSubpath()
        p.drawPath(path)
    elif name == "shuffle":
        p.drawPolyline([QPointF(s * 0.18, s * 0.30), QPointF(s * 0.44, s * 0.30), QPointF(s * 0.62, s * 0.70), QPointF(s * 0.82, s * 0.70)])
        p.drawPolyline([QPointF(s * 0.18, s * 0.70), QPointF(s * 0.44, s * 0.70), QPointF(s * 0.62, s * 0.30), QPointF(s * 0.82, s * 0.30)])
        p.drawPolyline([QPointF(s * 0.72, s * 0.21), QPointF(s * 0.82, s * 0.30), QPointF(s * 0.72, s * 0.39)])
        p.drawPolyline([QPointF(s * 0.72, s * 0.61), QPointF(s * 0.82, s * 0.70), QPointF(s * 0.72, s * 0.79)])
    elif name in ("repeat", "repeat_one"):
        p.drawRoundedRect(QRectF(s * 0.20, s * 0.28, s * 0.60, s * 0.44), s * 0.14, s * 0.14)
        p.drawPolyline([QPointF(s * 0.64, s * 0.20), QPointF(s * 0.74, s * 0.28), QPointF(s * 0.64, s * 0.36)])
        if name == "repeat_one":
            p.drawLine(QPointF(s * 0.50, s * 0.40), QPointF(s * 0.50, s * 0.60))
    elif name == "timer":
        p.drawEllipse(QPointF(s * 0.5, s * 0.56), s * 0.34, s * 0.34)
        p.drawLine(QPointF(s * 0.40, s * 0.09), QPointF(s * 0.60, s * 0.09))
        p.drawLine(QPointF(s * 0.50, s * 0.56), QPointF(s * 0.62, s * 0.39))
    elif name == "calendar":
        p.drawRoundedRect(QRectF(s * 0.12, s * 0.22, s * 0.76, s * 0.66), 2.0, 2.0)
        p.drawLine(QPointF(s * 0.12, s * 0.43), QPointF(s * 0.88, s * 0.43))
        for x in (0.31, 0.69):
            p.drawLine(QPointF(s * x, s * 0.11), QPointF(s * x, s * 0.29))
    elif name == "music":
        p.drawPolyline([QPointF(s * 0.38, s * 0.68), QPointF(s * 0.38, s * 0.26), QPointF(s * 0.74, s * 0.20), QPointF(s * 0.74, s * 0.62)])
        p.setBrush(c)
        p.drawEllipse(QPointF(s * 0.31, s * 0.71), s * 0.10, s * 0.08)
        p.drawEllipse(QPointF(s * 0.67, s * 0.65), s * 0.10, s * 0.08)
    elif name == "bolt":
        p.setBrush(c)
        p.setPen(Qt.PenStyle.NoPen)
        path = QPainterPath()
        path.moveTo(s * 0.56, s * 0.12)
        path.lineTo(s * 0.28, s * 0.54)
        path.lineTo(s * 0.47, s * 0.54)
        path.lineTo(s * 0.40, s * 0.88)
        path.lineTo(s * 0.74, s * 0.42)
        path.lineTo(s * 0.54, s * 0.42)
        path.closeSubpath()
        p.drawPath(path)
    elif name in ("volume_high", "volume_low", "volume_mute"):
        path = QPainterPath()
        path.moveTo(s * 0.18, s * 0.40)
        path.lineTo(s * 0.34, s * 0.40)
        path.lineTo(s * 0.52, s * 0.24)
        path.lineTo(s * 0.52, s * 0.76)
        path.lineTo(s * 0.34, s * 0.60)
        path.lineTo(s * 0.18, s * 0.60)
        path.closeSubpath()
        p.setBrush(c)
        p.drawPath(path)
        p.setBrush(Qt.BrushStyle.NoBrush)
        if name == "volume_mute":
            p.drawLine(QPointF(s * 0.64, s * 0.38), QPointF(s * 0.84, s * 0.62))
            p.drawLine(QPointF(s * 0.84, s * 0.38), QPointF(s * 0.64, s * 0.62))
        else:
            p.drawArc(QRectF(s * 0.48, s * 0.34, s * 0.22, s * 0.32), -55 * 16, 110 * 16)
            if name == "volume_high":
                p.drawArc(QRectF(s * 0.52, s * 0.22, s * 0.34, s * 0.56), -55 * 16, 110 * 16)
    elif name == "refresh":
        p.drawArc(QRectF(s * 0.22, s * 0.22, s * 0.56, s * 0.56), 35 * 16, 280 * 16)
        p.drawPolyline([QPointF(s * 0.66, s * 0.18), QPointF(s * 0.78, s * 0.30), QPointF(s * 0.64, s * 0.36)])
    elif name == "globe":
        p.drawEllipse(QRectF(s * 0.20, s * 0.20, s * 0.60, s * 0.60))
        p.drawEllipse(QRectF(s * 0.36, s * 0.20, s * 0.28, s * 0.60))
        p.drawLine(QPointF(s * 0.20, s * 0.50), QPointF(s * 0.80, s * 0.50))
    elif name == "plus":
        p.drawLine(QPointF(s * 0.50, s * 0.22), QPointF(s * 0.50, s * 0.78))
        p.drawLine(QPointF(s * 0.22, s * 0.50), QPointF(s * 0.78, s * 0.50))
    elif name == "back":
        p.drawLine(QPointF(s * 0.76, s * 0.50), QPointF(s * 0.24, s * 0.50))
        p.drawPolyline([QPointF(s * 0.44, s * 0.28), QPointF(s * 0.24, s * 0.50), QPointF(s * 0.44, s * 0.72)])
    elif name == "checklist":
        p.drawPolyline([QPointF(s * 0.20, s * 0.34), QPointF(s * 0.28, s * 0.42), QPointF(s * 0.40, s * 0.26)])
        p.drawLine(QPointF(s * 0.48, s * 0.34), QPointF(s * 0.80, s * 0.34))
        p.drawRoundedRect(QRectF(s * 0.20, s * 0.58, s * 0.16, s * 0.16), 1.5, 1.5)
        p.drawLine(QPointF(s * 0.48, s * 0.66), QPointF(s * 0.80, s * 0.66))
    elif name == "pulse":
        p.drawPolyline([QPointF(s*x, s*y) for x, y in (
            (0.08, 0.54), (0.27, 0.54), (0.40, 0.16), (0.58, 0.84), (0.70, 0.43), (0.77, 0.54), (0.92, 0.54)
        )])
    elif name == "clipboard":
        p.drawRoundedRect(QRectF(s*0.20, s*0.19, s*0.60, s*0.68), 2.4, 2.4)
        p.setBrush(c)
        p.drawRoundedRect(QRectF(s*0.38, s*0.12, s*0.24, s*0.12), 1.2, 1.2)
        for y, length in ((0.46, 0.3), (0.63, 0.2)):
            p.drawLine(QPointF(s*0.35, s*y), QPointF(s*(0.35+length), s*y))
    elif name == "folder":
        folder = QPainterPath()
        folder.moveTo(s*0.11, s*0.73)
        folder.lineTo(s*0.11, s*0.27)
        folder.quadTo(s*0.11, s*0.18, s*0.2, s*0.18)
        folder.lineTo(s*0.4, s*0.18)
        folder.lineTo(s*0.52, s*0.31)
        folder.lineTo(s*0.80, s*0.31)
        folder.quadTo(s*0.89, s*0.31, s*0.89, s*0.40)
        folder.lineTo(s*0.89, s*0.73)
        folder.quadTo(s*0.89, s*0.82, s*0.80, s*0.82)
        folder.lineTo(s*0.20, s*0.82)
        folder.quadTo(s*0.11, s*0.82, s*0.11, s*0.73)
        p.drawPath(folder)
        p.drawLine(QPointF(s*0.12, s*0.45), QPointF(s*0.88, s*0.45))
    elif name == "monitor":
        p.drawRoundedRect(QRectF(s * 0.14, s * 0.16, s * 0.72, s * 0.50), s * 0.07, s * 0.07)
        p.drawLine(QPointF(s * 0.50, s * 0.67), QPointF(s * 0.50, s * 0.82))
        p.drawLine(QPointF(s * 0.34, s * 0.83), QPointF(s * 0.66, s * 0.83))
    elif name == "pages":
        p.drawRoundedRect(QRectF(s * 0.18, s * 0.15, s * 0.55, s * 0.62), 2.0, 2.0)
        p.drawRoundedRect(QRectF(s * 0.34, s * 0.27, s * 0.48, s * 0.57), 2.0, 2.0)
        p.drawLine(QPointF(s * 0.44, s * 0.46), QPointF(s * 0.72, s * 0.46))
        p.drawLine(QPointF(s * 0.44, s * 0.60), QPointF(s * 0.68, s * 0.60))
    elif name == "grid":
        for x in (0.18, 0.55):
            for y in (0.18, 0.55):
                p.drawRoundedRect(QRectF(s * x, s * y, s * 0.28, s * 0.28), 2.2, 2.2)
    elif name == "keyboard":
        p.drawRoundedRect(QRectF(s * 0.10, s * 0.24, s * 0.80, s * 0.52), 3.0, 3.0)
        p.setBrush(c)
        p.setPen(Qt.PenStyle.NoPen)
        for x in (0.24, 0.42, 0.60, 0.78):
            p.drawRoundedRect(QRectF(s * (x - 0.045), s * 0.36, s * 0.09, s * 0.08), 1.0, 1.0)
        for x in (0.28, 0.46, 0.64):
            p.drawRoundedRect(QRectF(s * (x - 0.045), s * 0.51, s * 0.09, s * 0.08), 1.0, 1.0)
        p.drawRoundedRect(QRectF(s * 0.36, s * 0.64, s * 0.28, s * 0.06), 1.0, 1.0)
    elif name == "sparkles":
        p.setBrush(c)
        p.setPen(Qt.PenStyle.NoPen)
        star = QPainterPath()
        star.moveTo(s * 0.48, s * 0.08)
        star.lineTo(s * 0.61, s * 0.39)
        star.lineTo(s * 0.92, s * 0.50)
        star.lineTo(s * 0.61, s * 0.61)
        star.lineTo(s * 0.48, s * 0.92)
        star.lineTo(s * 0.37, s * 0.61)
        star.lineTo(s * 0.06, s * 0.50)
        star.lineTo(s * 0.37, s * 0.39)
        star.closeSubpath()
        p.drawPath(star)
        p.drawEllipse(QPointF(s * 0.80, s * 0.19), s * 0.07, s * 0.07)
        p.drawEllipse(QPointF(s * 0.20, s * 0.77), s * 0.05, s * 0.05)
    elif name == "palette":
        p.drawEllipse(QRectF(s * 0.18, s * 0.20, s * 0.64, s * 0.60))
        p.setBrush(c)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(s * 0.36, s * 0.40), s * 0.06, s * 0.06)
        p.drawEllipse(QPointF(s * 0.54, s * 0.34), s * 0.06, s * 0.06)
        p.drawEllipse(QPointF(s * 0.64, s * 0.52), s * 0.06, s * 0.06)
    elif name == "bell":
        path = QPainterPath()
        path.moveTo(s * 0.28, s * 0.64)
        path.lineTo(s * 0.28, s * 0.44)
        path.quadTo(s * 0.28, s * 0.22, s * 0.50, s * 0.22)
        path.quadTo(s * 0.72, s * 0.22, s * 0.72, s * 0.44)
        path.lineTo(s * 0.72, s * 0.64)
        p.drawPath(path)
        p.drawLine(QPointF(s * 0.20, s * 0.64), QPointF(s * 0.80, s * 0.64))
        p.drawArc(QRectF(s * 0.42, s * 0.64, s * 0.16, s * 0.14), 0, -180 * 16)
    elif name == "popout":
        p.drawPolyline([QPointF(s * 0.52, s * 0.24), QPointF(s * 0.22, s * 0.24), QPointF(s * 0.22, s * 0.78), QPointF(s * 0.76, s * 0.78), QPointF(s * 0.76, s * 0.48)])
        p.drawLine(QPointF(s * 0.48, s * 0.52), QPointF(s * 0.78, s * 0.22))
        p.drawPolyline([QPointF(s * 0.58, s * 0.22), QPointF(s * 0.78, s * 0.22), QPointF(s * 0.78, s * 0.42)])
    elif name == "trash":
        p.drawLine(QPointF(s * 0.22, s * 0.28), QPointF(s * 0.78, s * 0.28))
        p.drawLine(QPointF(s * 0.40, s * 0.20), QPointF(s * 0.60, s * 0.20))
        p.drawRoundedRect(QRectF(s * 0.28, s * 0.28, s * 0.44, s * 0.52), 1.5, 1.5)
        p.drawLine(QPointF(s * 0.42, s * 0.40), QPointF(s * 0.42, s * 0.68))
        p.drawLine(QPointF(s * 0.58, s * 0.40), QPointF(s * 0.58, s * 0.68))
    elif name == "more":
        p.setBrush(c)
        p.setPen(Qt.PenStyle.NoPen)
        for rx in (0.26, 0.50, 0.74):
            p.drawEllipse(QPointF(s * rx, s * 0.50), s * 0.06, s * 0.06)
    elif name == "file":
        path = QPainterPath()
        path.moveTo(s * 0.26, s * 0.18)
        path.lineTo(s * 0.60, s * 0.18)
        path.lineTo(s * 0.76, s * 0.34)
        path.lineTo(s * 0.76, s * 0.82)
        path.lineTo(s * 0.26, s * 0.82)
        path.closeSubpath()
        p.drawPath(path)

    p.end()
    if len(_PIXMAP_CACHE) > 256:
        _PIXMAP_CACHE.clear()
    _PIXMAP_CACHE[key] = pix
    return pix


def make_icon(name: str, color: str | QColor, size: int = 16) -> QIcon:
    """Return a QIcon backed by the cached vector pixmap."""
    return QIcon(make_pixmap(name, color, size))
