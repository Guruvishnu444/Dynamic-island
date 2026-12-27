"""Source icons, cover rendering and fallback artwork."""

from __future__ import annotations

from PySide6.QtCore import QFileInfo, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QLabel
import psutil

from edge_island.core.logger import get_logger
from edge_island.core.theme import THEME_COLORS, qcolor_from_hex, qt_css_color
from edge_island.modules._media_backend import MediaSnapshot

log = get_logger("modules.media")

_APP_EXE_MAP = {
    "spotify": "spotify.exe",
    "chrome": "chrome.exe",
    "msedge": "msedge.exe",
    "firefox": "firefox.exe",
    "brave": "brave.exe",
    "opera": "opera.exe",
    "vlc": "vlc.exe",
}


class MediaArtworkMixin:
    def _app_icon_image(self, snap: MediaSnapshot) -> QImage:
        key = (snap.app_id or snap.app_name).casefold()
        if key in self._app_icon_cache:
            return QImage(self._app_icon_cache[key])

        haystack = f"{snap.app_id} {snap.app_name}".casefold()
        executable = next(
            (exe for token, exe in _APP_EXE_MAP.items() if token in haystack), None
        )
        image = QImage()
        if executable:
            try:
                for proc in psutil.process_iter(["name", "exe"]):
                    info = proc.info
                    if str(info.get("name") or "").casefold() != executable:
                        continue
                    path = str(info.get("exe") or "")
                    if not path or not QFileInfo(path).exists():
                        continue
                    icon = self._icon_provider.icon(QFileInfo(path))
                    pixmap = icon.pixmap(32, 32)
                    if not pixmap.isNull():
                        image = pixmap.toImage()
                    break
            except Exception:
                log.debug("Could not read source application icon", exc_info=True)
        self._app_icon_cache[key] = QImage(image)
        return image

    @staticmethod
    def _cover_pixmap(
        image: QImage,
        size: int,
        dpr: float,
        radius: float,
        vinyl: bool = False,
        rotation: float = 0.0,
        accent: str = "currentColor",
        card: str = "transparent",
    ) -> QPixmap:
        pixel_size = max(1, round(size * dpr))
        scaled = image.scaled(
            pixel_size,
            pixel_size,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        left = max(0, (scaled.width() - pixel_size) // 2)
        top = max(0, (scaled.height() - pixel_size) // 2)
        result = QPixmap(pixel_size, pixel_size)
        result.fill(Qt.GlobalColor.transparent)
        painter = QPainter(result)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        clip = QPainterPath()
        if vinyl:
            clip.addEllipse(QRectF(0, 0, pixel_size, pixel_size))
        else:
            clip.addRoundedRect(QRectF(0, 0, pixel_size, pixel_size), radius * dpr, radius * dpr)
        painter.setClipPath(clip)
        painter.save()
        if vinyl:
            painter.translate(pixel_size / 2, pixel_size / 2)
            painter.rotate(rotation)
            painter.translate(-pixel_size / 2, -pixel_size / 2)
        painter.drawImage(
            QRectF(0, 0, pixel_size, pixel_size),
            scaled,
            QRectF(left, top, pixel_size, pixel_size),
        )
        painter.restore()
        if vinyl:
            groove = QColor(accent)
            groove.setAlphaF(0.18)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(groove, max(0.7, dpr)))
            for inset in (0.20, 0.32, 0.44):
                painter.drawEllipse(QRectF(
                    pixel_size * inset,
                    pixel_size * inset,
                    pixel_size * (1.0 - inset * 2),
                    pixel_size * (1.0 - inset * 2),
                ))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(qcolor_from_hex(card))
            hole = pixel_size * 0.18
            painter.drawEllipse(QRectF(
                (pixel_size - hole) / 2, (pixel_size - hole) / 2, hole, hole
            ))
        painter.end()
        result.setDevicePixelRatio(dpr)
        return result

    @staticmethod
    def _waveform_cover(size: int, radius: int, colors: tuple[str, str], dpr: float) -> QPixmap:
        """Fallback cover drawn once per scale and palette."""
        pixels = round(size * dpr)
        art = QPixmap(pixels, pixels)
        art.setDevicePixelRatio(dpr)
        art.fill(Qt.GlobalColor.transparent)
        p = QPainter(art)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        a, b = map(QColor, colors)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#222224"))
        p.drawRoundedRect(QRectF(0, 0, size, size), radius, radius)
        p.scale(size / 64, size / 64)
        for i, h in enumerate((7, 16, 34, 24, 13, 30, 40, 19, 8)):
            p.setBrush(a if i < 5 else b)
            p.drawRoundedRect(QRectF(10 + 5*i, 32 - h/2, 3.5, h), 1.75, 1.75)
        p.end()
        return art

    def _set_art_tile(
        self,
        label: QLabel,
        image: QImage | None,
        size: int,
        radius: int,
        muted: str,
        vinyl: bool = False,
    ) -> None:
        theme = self.ctx.theme.page_data(self.id) if self.ctx else {}
        card = str(theme.get("surface", "transparent"))
        neutral = str(theme.get("text_secondary", THEME_COLORS["text_secondary"]))
        colors = self.ctx.theme.page_accents(self.id) if self.ctx else (muted, muted)
        rotation = round(self._vinyl_angle / 2.0) * 2.0 if vinyl and image is not None else 0.0
        token = (self._snapshot.art_key, self._art_source, card, neutral, colors, size, vinyl, rotation, label.devicePixelRatioF())
        if label.property("artToken") == token:
            return
        label.setProperty("artToken", token)
        shape = f"{size // 2}px" if vinyl else f"{radius}px"
        style = f"background-color: {qt_css_color(card)}; border-radius: {shape};"
        if style != label.styleSheet():
            label.setStyleSheet(style)
        if image is not None and not image.isNull():
            label.setPixmap(self._cover_pixmap(
                image, size, label.devicePixelRatioF(), radius, vinyl, rotation, neutral, card
            ))
        else:
            label.setPixmap(self._waveform_cover(size, radius, colors, label.devicePixelRatioF()))
