"""Pure media-art validation and display helper tests."""

from __future__ import annotations

import base64

from PySide6.QtCore import QBuffer, QByteArray, QIODevice
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage
from PySide6.QtWidgets import QApplication

from edge_island.modules.media_art import (
    ArtworkMemoryCache,
    artwork_key,
    artists_match,
    choose_artist_album_text,
    decode_thumbnail_chunks,
    elide_text,
    ease_bar_value,
    marquee_offset,
    validate_thumbnail,
)


def _png(image: QImage) -> bytes:
    data = QByteArray()
    buffer = QBuffer(data)
    assert buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buffer, "PNG")
    buffer.close()
    return bytes(data)


def _jpeg(image: QImage) -> bytes:
    data = QByteArray()
    buffer = QBuffer(data)
    assert buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buffer, "JPEG", 82)
    buffer.close()
    return bytes(data)


def test_thumbnail_validation_rejects_tiny_transparent_and_app_icon() -> None:
    tiny = QImage(64, 64, QImage.Format.Format_RGB32)
    tiny.fill(QColor("red"))
    assert validate_thumbnail(_png(tiny)).reason == "too-small"

    transparent = QImage(128, 128, QImage.Format.Format_ARGB32)
    transparent.fill(QColor(0, 0, 0, 0))
    assert validate_thumbnail(_png(transparent)).reason == "fully-transparent"

    icon = QImage(128, 128, QImage.Format.Format_RGB32)
    for y in range(icon.height()):
        for x in range(icon.width()):
            icon.setPixelColor(x, y, QColor(20 + x, 30 + y, 150 + x // 2))
    assert validate_thumbnail(_png(icon), app_icon=icon).reason == "source-app-icon"

    # Browser icons can be re-encoded or returned at a slightly different
    # resolution, so a close pixel match must be rejected too.
    assert validate_thumbnail(_jpeg(icon), app_icon=icon).reason == "source-app-icon"


def test_thumbnail_validation_accepts_valid_cover() -> None:
    cover = QImage(600, 600, QImage.Format.Format_RGB32)
    cover.fill(QColor("#b30e2f"))
    result = validate_thumbnail(_png(cover))
    assert result.reason == "valid"
    assert result.image is not None
    assert (result.image.width(), result.image.height()) == (600, 600)


def test_artwork_cache_is_lru_and_uses_app_and_track_metadata() -> None:
    cache = ArtworkMemoryCache(capacity=2)
    first = artwork_key("Chrome", "One", "Artist", "Album")
    second = artwork_key("Spotify", "Two", "Artist", "Album")
    third = artwork_key("Chrome", "Three", "Artist", "Album")
    image = QImage(100, 100, QImage.Format.Format_RGB32)
    image.fill(QColor("blue"))

    cache.put(first, image)
    cache.put(second, image)
    assert cache.get(first) is not None
    cache.put(third, image)

    assert cache.get(second) is None
    assert cache.get(first) is not None
    assert len(cache) == 2
    cache.discard(first)
    assert cache.get(first) is None
    assert len(cache) == 1


def test_artist_match_marquee_elide_and_bar_easing() -> None:
    assert artists_match("Beyoncé", "BEYONCE")
    assert not artists_match("Artist One", "Artist Two")
    assert choose_artist_album_text("Artist", "A very long album", len, 10) == "Artist"
    assert choose_artist_album_text("Artist", "Album", len, 20) == "Artist · Album"

    app = QApplication.instance() or QApplication([])
    assert app is not None
    metrics = QFontMetrics(QFont("Segoe UI", 10))
    assert elide_text("A very long music title", metrics, 70).endswith("…")
    assert elide_text("Short", metrics, 200) == "Short"

    assert marquee_offset(1.0, 300, 120) == 0.0
    assert marquee_offset(2.0, 300, 120) > 0.0
    assert marquee_offset(2.0, 100, 120) == 0.0

    halfway = ease_bar_value(0.0, 100.0, 0.1)
    assert 0.0 < halfway < 100.0
    assert ease_bar_value(halfway, 100.0, 1.0) > halfway


def test_power_shell_artwork_chunks_decode_with_size_guard() -> None:
    payload = b"thumbnail fixture bytes"
    encoded = base64.b64encode(payload).decode("ascii")
    chunks = [encoded[index : index + 8] for index in range(0, len(encoded), 8)]
    assert decode_thumbnail_chunks(chunks, len(payload)) == payload
    try:
        decode_thumbnail_chunks(chunks, len(payload) + 1)
    except ValueError as exc:
        assert "byte count" in str(exc)
    else:
        raise AssertionError("a mismatched PowerShell byte count must be rejected")
