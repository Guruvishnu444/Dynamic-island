"""Validated artwork and pure display helpers for the media module."""

from __future__ import annotations

import base64
import binascii
from collections import OrderedDict
from dataclasses import dataclass
import math
import unicodedata
from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontMetrics, QImage


ArtworkKey = tuple[str, str, str, str]


@dataclass(frozen=True)
class ArtValidation:
    image: QImage | None
    reason: str


def artwork_key(app_id: str, title: str, artist: str, album: str) -> ArtworkKey:
    """Build a stable key from the source app and track metadata."""
    return (
        str(app_id or "").strip().casefold(),
        str(title or "").strip(),
        str(artist or "").strip(),
        str(album or "").strip(),
    )


def _rgba_bytes(image: QImage) -> bytes:
    rgba = image.convertToFormat(QImage.Format.Format_RGBA8888)
    bits = rgba.constBits()
    return bytes(bits[: rgba.sizeInBytes()])


def images_identical(first: QImage, second: QImage) -> bool:
    """Compare normalized pixels to reject an app icon used as track art."""
    if first.isNull() or second.isNull():
        return False
    mode = Qt.TransformationMode.SmoothTransformation
    aspect = Qt.AspectRatioMode.IgnoreAspectRatio
    target = first.scaled(32, 32, aspect, mode)
    candidate = second.scaled(32, 32, aspect, mode)
    target_bytes = _rgba_bytes(target)
    candidate_bytes = _rgba_bytes(candidate)
    if target_bytes == candidate_bytes:
        return True

    # SMTC can re-encode an app icon or return it at a different resolution.
    # Compare normalized RGB pixels with a small tolerance for scaling/compression
    # while requiring the whole image to match closely to avoid rejecting covers.
    pixel_count = 32 * 32
    total_error = 0
    close_pixels = 0
    for offset in range(0, len(target_bytes), 4):
        pixel_error = sum(
            abs(target_bytes[offset + channel] - candidate_bytes[offset + channel])
            for channel in range(3)
        )
        total_error += pixel_error
        if pixel_error <= 54:
            close_pixels += 1
    mean_error = total_error / (pixel_count * 3)
    return mean_error <= 9.0 and close_pixels / pixel_count >= 0.94


def validate_thumbnail(
    data: bytes | bytearray | memoryview | None,
    app_icon: QImage | None = None,
    min_dimension: int = 96,
    max_pixels: int = 16_000_000,
    max_bytes: int = 5 * 1024 * 1024,
) -> ArtValidation:
    """Decode thumbnail bytes and reject unsafe or unusable artwork."""
    if not data:
        return ArtValidation(None, "missing")
    raw = bytes(data)
    if len(raw) > max_bytes:
        return ArtValidation(None, "too-large")
    image = QImage.fromData(raw)
    if image.isNull():
        return ArtValidation(None, "decode-failed")
    if image.width() < min_dimension or image.height() < min_dimension:
        return ArtValidation(None, "too-small")
    if image.width() * image.height() > max_pixels:
        return ArtValidation(None, "too-large")
    if image.hasAlphaChannel() and not any(_rgba_bytes(image)[3::4]):
        return ArtValidation(None, "fully-transparent")
    if app_icon is not None and images_identical(image, app_icon):
        return ArtValidation(None, "source-app-icon")
    return ArtValidation(image, "valid")


def decode_thumbnail_chunks(chunks: list[str], declared_bytes: int, max_bytes: int = 5 * 1024 * 1024) -> bytes:
    """Decode a bounded base64 chunk stream and verify its declared byte count."""
    if declared_bytes < 0 or declared_bytes > max_bytes:
        raise ValueError("thumbnail byte count is outside the allowed limit")
    encoded = "".join(chunks)
    if len(encoded) > ((max_bytes + 2) // 3) * 4:
        raise ValueError("encoded thumbnail exceeds the allowed limit")
    try:
        decoded = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("thumbnail base64 is invalid") from exc
    if len(decoded) != declared_bytes:
        raise ValueError("thumbnail byte count did not match its metadata")
    return decoded


class ArtworkMemoryCache:
    """Decoded-image LRU cache keyed by app ID, title, artist, and album."""

    def __init__(self, capacity: int = 24) -> None:
        self.capacity = max(1, int(capacity))
        self._items: OrderedDict[ArtworkKey, QImage] = OrderedDict()

    def get(self, key: ArtworkKey) -> QImage | None:
        image = self._items.get(key)
        if image is None:
            return None
        self._items.move_to_end(key)
        return QImage(image)

    def put(self, key: ArtworkKey, image: QImage) -> None:
        if image.isNull():
            return
        self._items[key] = QImage(image)
        self._items.move_to_end(key)
        while len(self._items) > self.capacity:
            self._items.popitem(last=False)

    def discard(self, key: ArtworkKey) -> None:
        """Remove an entry that was later identified as a source-app icon."""
        self._items.pop(key, None)

    def __len__(self) -> int:
        return len(self._items)


def normalize_artist(value: str) -> str:
    """Normalize artist names with NFKD, case folding, and punctuation spacing."""
    decomposed = unicodedata.normalize("NFKD", str(value or ""))
    without_marks = "".join(char for char in decomposed if not unicodedata.combining(char))
    folded = "".join(char if char.isalnum() else " " for char in without_marks.casefold())
    return " ".join(folded.split())


def artists_match(expected: str, candidate: str) -> bool:
    left = normalize_artist(expected)
    right = normalize_artist(candidate)
    return bool(left and right and left == right)


def choose_artist_album_text(
    artist: str,
    album: str,
    text_width: Callable[[str], float],
    available_width: float,
) -> str:
    """Drop the album first when artist and album do not fit on one line."""
    artist = str(artist or "").strip()
    album = str(album or "").strip()
    if artist and album:
        combined = f"{artist} · {album}"
        return combined if text_width(combined) <= available_width else artist
    return artist or album


def elide_text(
    text: str,
    metrics: QFontMetrics,
    available_width: int,
    direction: Qt.LayoutDirection = Qt.LayoutDirection.LayoutDirectionAuto,
) -> str:
    """Use Qt font metrics and automatic direction for a single clipped line."""
    if available_width <= 0:
        return ""
    mode = (
        Qt.TextElideMode.ElideLeft
        if direction == Qt.LayoutDirection.RightToLeft
        else Qt.TextElideMode.ElideRight
    )
    return metrics.elidedText(
        str(text or ""),
        mode,
        available_width,
    )


def marquee_offset(
    elapsed_seconds: float,
    text_width: float,
    viewport_width: float,
    delay_seconds: float = 1.2,
    speed_px_per_second: float = 30.0,
    gap_px: float = 36.0,
) -> float:
    """Return a delayed, looped leftward marquee offset."""
    overflow = max(0.0, text_width - viewport_width)
    if overflow <= 0.0 or elapsed_seconds <= delay_seconds:
        return 0.0
    travel = overflow + max(0.0, gap_px)
    if travel <= 0.0:
        return 0.0
    return ((elapsed_seconds - delay_seconds) * max(0.0, speed_px_per_second)) % travel


def ease_bar_value(
    current: float, target: float, elapsed_seconds: float, duration_seconds: float = 0.3
) -> float:
    """Ease a sampled meter toward its target without a visible step."""
    values = (current, target, elapsed_seconds, duration_seconds)
    if not all(math.isfinite(value) for value in values):
        return current
    if duration_seconds <= 0.0 or elapsed_seconds <= 0.0:
        return current
    factor = 1.0 - math.exp(-5.0 * elapsed_seconds / duration_seconds)
    return current + (target - current) * factor
