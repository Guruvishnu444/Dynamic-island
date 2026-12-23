"""Event-driven Windows SMTC media controller, album art tinting, and multi-session switcher."""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
import json
import math
import subprocess
import threading
import time
from typing import Any, Optional

import psutil
from PySide6.QtCore import QEasingCurve, QFileInfo, QObject, QPropertyAnimation, QRectF, QSize, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import (
    QColor,
    QMouseEvent,
    QFont,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QComboBox,
    QFileIconProvider,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyleOptionButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from edge_island.core.activity_manager import Activity
from edge_island.core.logger import get_logger
from edge_island.core.module_base import IslandModule, ModuleContext
from edge_island.core.theme import THEME_COLORS, contrast_text_for, qcolor_from_hex, qt_css_color
from edge_island.core.winutil import system_reduced_motion
from edge_island.modules.media_art import (
    ArtworkKey,
    ArtworkMemoryCache,
    artwork_key,
    choose_artist_album_text,
    decode_thumbnail_chunks,
    ease_bar_value,
    elide_text,
    marquee_offset,
    validate_thumbnail,
)
from edge_island.ui.widgets.icons import make_icon

log = get_logger("modules.media")

_APP_NAME_MAP = {
    "spotify": "Spotify",
    "chrome": "Chrome",
    "msedge": "Edge",
    "firefox": "Firefox",
    "brave": "Brave",
    "opera": "Opera",
    "vlc": "VLC",
    "foobar2000": "foobar2000",
    "musicbee": "MusicBee",
    "itunes": "iTunes",
    "applemusic": "Apple Music",
    "microsoft.zunemusic": "Media Player",
}

_APP_EXE_MAP = {
    "spotify": "spotify.exe",
    "chrome": "chrome.exe",
    "msedge": "msedge.exe",
    "firefox": "firefox.exe",
    "brave": "brave.exe",
    "opera": "opera.exe",
    "vlc": "vlc.exe",
}


def _friendly_app_name(aumid: str) -> str:
    if not aumid:
        return "Media"
    low = aumid.lower()
    for key, label in _APP_NAME_MAP.items():
        if key in low:
            return label
    base = aumid.split("!")[0].split("\\")[-1].removesuffix(".exe")
    return base[:18].capitalize() if base else "Media"


def _format_duration(seconds: float) -> str:
    sec = max(0, int(seconds))
    m, s = divmod(sec, 60)
    h, m = divmod(m, 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


@dataclass
class MediaSnapshot:
    session_id: str = ""
    app_id: str = ""
    app_name: str = ""
    title: str = ""
    artist: str = ""
    album: str = ""
    status: str = "CLOSED"
    is_playing: bool = False
    position_sec: float = 0.0
    duration_sec: float = 0.0
    can_play_pause: bool = False
    can_next: bool = False
    can_prev: bool = False
    can_seek: bool = False
    can_shuffle: bool = False
    can_repeat: bool = False
    shuffle: bool = False
    repeat_mode: str = "NONE"
    art_key: ArtworkKey = ("", "", "", "")
    art_bytes: Optional[bytes] = None
    updated_mono: float = 0.0
    available_sessions: list[tuple[str, str]] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.available_sessions is None:
            self.available_sessions = []


class _MediaSignals(QObject):
    snapshot_ready = Signal(object)
    fallback_notice = Signal(str)


class _MusicSpectrumWidget(QWidget):
    """Compact mirrored spectrum that uses loopback bins when opted in."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._levels = [0.05] * 24
        self._color = qcolor_from_hex(THEME_COLORS["accent"])
        self.end_color = QColor(self._color)
        self._active = False
        self.setMinimumWidth(72)
        self.setMaximumWidth(104)
        self.setFixedHeight(54)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def sizeHint(self) -> QSize:
        return QSize(104, 54)

    def set_levels(self, levels: list[float], color: str, active: bool) -> None:
        self._levels = [max(0.035, min(1.0, float(value))) for value in levels[:24]]
        self._levels.extend([0.035] * (24 - len(self._levels)))
        self._color = QColor(color)
        self._active = bool(active)
        self.update()

    def paintEvent(self, _event: Any) -> None:
        width = self.width()
        height = self.height()
        if width <= 0 or height <= 0:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        count = len(self._levels)
        gap = min(2.0, width / (count * 2.0))
        bar_width = max(1.5, (width - gap * (count - 1)) / count)
        center_y = height / 2.0
        maximum_bar = height * 0.78

        baseline = QColor(self._color)
        baseline.setAlpha(28 if self._active else 14)
        painter.setPen(QPen(baseline, 1.0))
        painter.drawLine(0, round(center_y), width, round(center_y))

        start = QColor(self._color)
        end = QColor(self.end_color)
        start.setAlpha(219 if self._active else 62)
        end.setAlpha(232 if self._active else 76)
        gradient = QLinearGradient(0.0, 0.0, float(width), 0.0)
        gradient.setColorAt(0.0, start)
        gradient.setColorAt(0.48, start.lighter(120))
        gradient.setColorAt(1.0, end)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(gradient)

        for index, level in enumerate(self._levels):
            bar_height = max(3.0, maximum_bar * level)
            x = index * (bar_width + gap)
            rect = QRectF(x, center_y - bar_height / 2.0, bar_width, bar_height)
            painter.drawRoundedRect(rect, bar_width / 2.0, bar_width / 2.0)


class _ProgressSlider(QSlider):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setFixedHeight(20)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("Playback position")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._track = QColor()
        self._accent = QColor()
        self._end_color = QColor()
        self._hovered = False
        self._dragging = False

    def set_theme_colors(self, track: str, accent: str, end: str) -> None:
        self._track = qcolor_from_hex(track)
        self._accent = qcolor_from_hex(accent)
        self._end_color = qcolor_from_hex(end)
        self.update()

    def _value_from_x(self, x: float) -> int:
        inset = 7.0
        span = max(1.0, self.width() - inset * 2)
        ratio = max(0.0, min(1.0, (x - inset) / span))
        return round(self.minimum() + ratio * (self.maximum() - self.minimum()))

    def enterEvent(self, event: Any) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: Any) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self._dragging = True
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.setSliderDown(True)
            self.setValue(self._value_from_x(event.position().x()))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging:
            self.setValue(self._value_from_x(event.position().x()))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self.setValue(self._value_from_x(event.position().x()))
            self._dragging = False
            self.setSliderDown(False)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: Any) -> None:
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Home,
                           Qt.Key.Key_End, Qt.Key.Key_PageUp, Qt.Key.Key_PageDown):
            self.setSliderDown(True)
            super().keyPressEvent(event)
            self.setSliderDown(False)
            return
        super().keyPressEvent(event)

    def paintEvent(self, _event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        inset = 7.0
        center_y = self.height() / 2.0
        thickness = 6.0 if self._hovered or self._dragging else 4.0
        track = QRectF(inset, center_y - thickness / 2, max(1.0, self.width() - 2 * inset), thickness)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._track)
        painter.drawRoundedRect(track, 2.0, 2.0)

        value_range = max(1, self.maximum() - self.minimum())
        ratio = max(0.0, min(1.0, (self.value() - self.minimum()) / value_range))
        head_x = track.left() + ratio * track.width()
        fill = QRectF(track.left(), track.top(), max(0.0, head_x - track.left()), track.height())
        gradient = QLinearGradient(track.left(), 0, max(track.left()+1, head_x), 0)
        gradient.setColorAt(0, self._accent)
        gradient.setColorAt(1, self._end_color)
        painter.setBrush(gradient if self.isEnabled() else self.palette().color(QPalette.ColorRole.Mid))
        painter.drawRoundedRect(fill, 2.0, 2.0)

        radius = 6.0 if self._hovered or self._dragging else 4.5
        painter.setBrush(self._end_color if self.isEnabled() else self.palette().color(QPalette.ColorRole.Mid))
        if self.hasFocus():
            painter.setPen(QPen(qcolor_from_hex(THEME_COLORS["text_primary"]), 1.0))
        painter.drawEllipse(QRectF(head_x - radius, center_y - radius, radius * 2, radius * 2))


class _FeedbackButton(QPushButton):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("transport", True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._press_scale = 1.0
        self._animations_enabled = True
        self._press_animation = QVariantAnimation(self)
        self._press_animation.valueChanged.connect(self._set_press_scale)
        self.pressed.connect(lambda: self._animate_press_scale(0.89))
        self.released.connect(lambda: self._animate_press_scale(1.0))

    def set_animations_enabled(self, enabled: bool) -> None:
        self._animations_enabled = bool(enabled)
        if not self._animations_enabled:
            self._press_animation.stop()
            self._press_scale = 1.0
            self.update()

    def _animate_press_scale(self, target: float) -> None:
        if not self._animations_enabled:
            self._press_scale = 1.0
            self.update()
            return
        self._press_animation.stop()
        self._press_animation.setStartValue(self._press_scale)
        self._press_animation.setEndValue(target)
        pressed = target < self._press_scale
        self._press_animation.setDuration(70 if pressed else 140)
        self._press_animation.setEasingCurve(
            QEasingCurve.Type.OutCubic if pressed else QEasingCurve.Type.OutBack
        )
        self._press_animation.start()

    def _set_press_scale(self, value: Any) -> None:
        self._press_scale = float(value)
        self.update()

    def paintEvent(self, _event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.translate(self.width() / 2.0, self.height() / 2.0)
        painter.scale(self._press_scale, self._press_scale)
        painter.translate(-self.width() / 2.0, -self.height() / 2.0)
        option = QStyleOptionButton()
        self.initStyleOption(option)
        self.style().drawControl(QStyle.ControlElement.CE_PushButton, option, painter, self)


class _MarqueeLabel(QLabel):
    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full_text = text
        self._active = False
        self._slide_offset = 0.0
        self._started_mono = time.monotonic()
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self.update)

    def set_marquee_text(self, text: str) -> None:
        if text != self._full_text:
            self._full_text = text
            self._started_mono = time.monotonic()
        super().setText(text)
        self._sync_timer()
        self.update()

    def set_active(self, active: bool) -> None:
        if self._active == active:
            return
        self._active = bool(active)
        self._sync_timer()
        self.update()

    def set_slide_offset(self, offset: float) -> None:
        self._slide_offset = float(offset)
        self.update()

    def _sync_timer(self) -> None:
        overflows = self.fontMetrics().horizontalAdvance(self._full_text) > self.width()
        if self._active and overflows and not self._timer.isActive():
            self._started_mono = time.monotonic()
            self._timer.start()
        elif (not self._active or not overflows) and self._timer.isActive():
            self._timer.stop()

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        self._sync_timer()

    def paintEvent(self, _event: Any) -> None:
        if not self._full_text or self.width() <= 0 or self.height() <= 0:
            return
        metrics = self.fontMetrics()
        text_width = metrics.horizontalAdvance(self._full_text)
        overflow = text_width > self.width()
        if not overflow or not self._active:
            direction = self.layoutDirection()
            display = elide_text(self._full_text, metrics, self.width(), direction)
            painter = QPainter(self)
            painter.setFont(self.font())
            painter.setPen(self.palette().color(QPalette.ColorRole.WindowText))
            painter.translate(self._slide_offset, 0.0)
            painter.drawText(
                self.rect(),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                display,
            )
            return

        dpr = self.devicePixelRatioF()
        layer = QImage(self.size() * dpr, QImage.Format.Format_ARGB32_Premultiplied)
        layer.setDevicePixelRatio(dpr)
        layer.fill(Qt.GlobalColor.transparent)
        painter = QPainter(layer)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.setFont(self.font())
        painter.setPen(self.palette().color(QPalette.ColorRole.WindowText))
        painter.translate(self._slide_offset, 0.0)
        baseline = (self.height() + metrics.ascent() - metrics.descent()) / 2
        gap = 36.0
        offset = marquee_offset(time.monotonic() - self._started_mono, text_width, self.width(), gap_px=gap)
        if self.layoutDirection() == Qt.LayoutDirection.RightToLeft:
            first_x = self.width() - text_width + offset
            painter.drawText(first_x, baseline, self._full_text)
            painter.drawText(first_x - text_width - gap, baseline, self._full_text)
        else:
            first_x = -offset
            painter.drawText(first_x, baseline, self._full_text)
            painter.drawText(first_x + text_width + gap, baseline, self._full_text)
        painter.end()

        mask = QLinearGradient(0, 0, self.width(), 0)
        mask.setColorAt(0.0, qcolor_from_hex(THEME_COLORS["transparent"]))
        mask.setColorAt(0.08, qcolor_from_hex(THEME_COLORS["mask_black"]))
        mask.setColorAt(0.92, qcolor_from_hex(THEME_COLORS["mask_black"]))
        mask.setColorAt(1.0, qcolor_from_hex(THEME_COLORS["transparent"]))
        mask_painter = QPainter(layer)
        mask_painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        mask_painter.fillRect(layer.rect(), mask)
        mask_painter.end()
        target = QPainter(self)
        target.drawImage(0, 0, layer)


_PS_SMTC_HELPER = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$mode = [string]$ExecutionContext.SessionState.LanguageMode
if ($mode -eq 'ConstrainedLanguage') {
    Write-Output ('{"ok":false,"reason":"ConstrainedLanguage"}')
    exit 2
}

Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and
    $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
$asTaskAction = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and
    $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction'
})[0]

Function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}

[Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager,Windows.Media.Control,ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties,Windows.Media.Control,ContentType=WindowsRuntime] | Out-Null
[Windows.Media.MediaPlaybackAutoRepeatMode,Windows.Media,ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.Streams.DataReader,Windows.Storage.Streams,ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.Streams.IRandomAccessStreamWithContentType,Windows.Storage.Streams,ContentType=WindowsRuntime] | Out-Null

$mgr = Await ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
Write-Output ('{"ok":true,"event":"ready","mode":"' + $mode + '"}')

$selectedSid = ''
$lastArtKey = ''
$script:artRetryKey = ''
$script:artRetryCount = 0
$script:artRetryTimes = @()
$paused = $false
$lastSig = ''
$readTask = $null

Function Emit-Snapshot([bool]$force) {
    $sessions = @($mgr.GetSessions())
    $sids = @()
    $map = @{}
    $idx = 0
    foreach ($s in $sessions) {
        $aumid = $s.SourceAppUserModelId
        if (-not $aumid) { $aumid = "session_$idx" }
        $sid = if ($map.ContainsKey($aumid)) { "$aumid#$idx" } else { $aumid }
        $map[$sid] = $s
        $sids += $sid
        $idx++
    }
    if ($sids.Count -eq 0) {
        if ($force -or $script:lastSig -ne 'EMPTY') {
            $script:lastSig = 'EMPTY'
            $obj = @{ ok = $true; event = 'snap'; empty = $true }
            Write-Output ($obj | ConvertTo-Json -Compress)
        }
        return
    }
    if (-not $script:selectedSid -or -not $map.ContainsKey($script:selectedSid)) {
        $cur = $mgr.GetCurrentSession()
        if ($cur) {
            $ca = $cur.SourceAppUserModelId
            $match = $sids | Where-Object { $_.StartsWith($ca) } | Select-Object -First 1
            $script:selectedSid = if ($match) { $match } else { $sids[0] }
        } else {
            $script:selectedSid = $sids[0]
        }
    }
    $sess = $map[$script:selectedSid]
    $aumid = $sess.SourceAppUserModelId
    if (-not $aumid) { $aumid = $script:selectedSid }
    $info = $sess.GetPlaybackInfo()
    $tl = $sess.GetTimelineProperties()
    $props = $null
    try {
        $props = Await ($sess.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties])
    } catch { $props = $null }

    $title = if ($props -and $props.Title) { $props.Title.Trim() } else { '' }
    $artist = if ($props -and $props.Artist) { $props.Artist.Trim() } else { '' }
    $album = if ($props -and $props.AlbumTitle) { $props.AlbumTitle.Trim() } else { '' }
    $status = if ($info -and $info.PlaybackStatus) { $info.PlaybackStatus.ToString().ToUpper() } else { 'CLOSED' }
    $pos = if ($tl -and $tl.Position) { [Math]::Max(0.0, $tl.Position.TotalSeconds) } else { 0.0 }
    $dur = if ($tl -and $tl.EndTime) { [Math]::Max(0.0, $tl.EndTime.TotalSeconds) } else { 0.0 }
    $controls = if ($info) { $info.Controls } else { $null }
    $rep = if ($info -and $info.AutoRepeatMode) { $info.AutoRepeatMode.ToString().ToUpper() } else { 'NONE' }
    $shuf = if ($info -and $info.IsShuffleActive) { [bool]$info.IsShuffleActive } else { $false }
    $artKey = if ($title -or $artist) { "$aumid|$title|$artist|$album" } else { '' }

    $now = [Environment]::TickCount64
    if ($artKey -ne $script:artRetryKey) {
        $script:artRetryKey = $artKey
        $script:artRetryCount = 0
        $script:artRetryTimes = if ($artKey) { @(($now + 300), ($now + 1000), ($now + 2500)) } else { @() }
    }
    $artRetryDue = $false
    if ($artKey) {
        $artRetryDue = $script:artRetryCount -eq 0
        if ($script:artRetryCount -gt 0 -and $script:artRetryCount -le 3) {
            $artRetryDue = $now -ge $script:artRetryTimes[$script:artRetryCount - 1]
        }
    }

    $sig = "$($script:selectedSid)|$status|$title|$artist|$album|$([int]$pos)|$([int]$dur)|$shuf|$rep|$($sids.Count)"
    if (-not $force -and $sig -eq $script:lastSig -and -not $artRetryDue) {
        return
    }
    $script:lastSig = $sig

    $artBytes = $null
    if ($artRetryDue -and $props -and $props.Thumbnail -and $artKey -and $artKey -ne $script:lastArtKey) {
        try {
            $stream = Await ($props.Thumbnail.OpenReadAsync()) ([Windows.Storage.Streams.IRandomAccessStreamWithContentType])
            $sz = [int]$stream.Size
            if ($sz -gt 0 -and $sz -le 5242880) {
                $reader = [Windows.Storage.Streams.DataReader]::new($stream.GetInputStreamAt(0))
                $loaded = Await ($reader.LoadAsync([uint32]$sz)) ([uint32])
                if ($loaded -eq $sz) {
                    $artBytes = New-Object byte[] $loaded
                    $reader.ReadBytes($artBytes)
                }
                $reader.Dispose()
            }
            $stream.Dispose()
        } catch {}
    }
    if ($artKey -and $artRetryDue -and $script:artRetryCount -lt 4) { $script:artRetryCount++ }
    $artB64 = if ($artBytes) { [Convert]::ToBase64String($artBytes) } else { '' }
    $artChunkSize = 49152
    $artChunkCount = if ($artB64) { [int][Math]::Ceiling($artB64.Length / $artChunkSize) } else { 0 }

    $obj = @{
        ok = $true
        event = 'snap'
        sid = $script:selectedSid
        aumid = $aumid
        title = $title
        artist = $artist
        album = $album
        status = $status
        pos = $pos
        dur = $dur
        can_pp = [bool]($controls -and ($controls.IsPlayPauseToggleEnabled -or $controls.IsPlayEnabled -or $controls.IsPauseEnabled))
        can_next = [bool]($controls -and $controls.IsNextEnabled)
        can_prev = [bool]($controls -and $controls.IsPreviousEnabled)
        can_seek = [bool]($controls -and $controls.IsPlaybackPositionEnabled -and $dur -gt 0)
        can_shuf = [bool]($controls -and $controls.IsShuffleEnabled)
        can_rep = [bool]($controls -and $controls.IsRepeatEnabled)
        shuf = $shuf
        rep = $rep
        art_key = $artKey
        art_byte_count = if ($artBytes) { $artBytes.Length } else { 0 }
        art_chunk_count = $artChunkCount
        sessions = $sids
    }
    Write-Output ($obj | ConvertTo-Json -Compress)
    for ($chunkIndex = 0; $chunkIndex -lt $artChunkCount; $chunkIndex++) {
        $start = $chunkIndex * $artChunkSize
        $length = [Math]::Min($artChunkSize, $artB64.Length - $start)
        $chunk = $artB64.Substring($start, $length)
        $chunkObj = @{ ok = $true; event = 'art_chunk'; key = $artKey; data = $chunk }
        Write-Output ($chunkObj | ConvertTo-Json -Compress)
    }
}

Emit-Snapshot $true
while ($true) {
    if ($null -eq $readTask) {
        $readTask = [Console]::In.ReadLineAsync()
    }
    $waitMs = if ($paused) { 2500 } elseif ($script:lastSig -eq 'EMPTY') { 2000 } else { 900 }
    if ($script:artRetryKey -and $script:artRetryCount -gt 0 -and $script:artRetryCount -le 3) {
        $retryIn = [int][Math]::Max(1, $script:artRetryTimes[$script:artRetryCount - 1] - [Environment]::TickCount64)
        $waitMs = [Math]::Min($waitMs, $retryIn)
    }
    if ($readTask.Wait($waitMs)) {
        $line = $readTask.Result
        $readTask = $null
        if ($null -eq $line) { break }
        $line = $line.Trim()
        if (-not $line) { continue }
        try {
            $cmd = $line | ConvertFrom-Json
            if ($cmd.cmd -eq 'quit') { break }
            if ($cmd.cmd -eq 'pause') { $paused = $true; continue }
            if ($cmd.cmd -eq 'resume') { $paused = $false; Emit-Snapshot $true; continue }
            if ($cmd.cmd -eq 'art_ok' -and $cmd.key) {
                $script:lastArtKey = [string]$cmd.key
                if ($script:artRetryKey -eq $script:lastArtKey) { $script:artRetryCount = 4 }
                continue
            }
            if ($cmd.cmd -eq 'select' -and $cmd.sid) {
                $script:selectedSid = [string]$cmd.sid
                Emit-Snapshot $true
                continue
            }
            $sessions = @($mgr.GetSessions())
            $target = $sessions | Where-Object { $_.SourceAppUserModelId -eq $script:selectedSid } | Select-Object -First 1
            if (-not $target) { $target = $mgr.GetCurrentSession() }
            if ($target) {
                if ($cmd.cmd -eq 'play_pause') { Await ($target.TryTogglePlayPauseAsync()) ([bool]) | Out-Null }
                elseif ($cmd.cmd -eq 'next') { Await ($target.TrySkipNextAsync()) ([bool]) | Out-Null }
                elseif ($cmd.cmd -eq 'prev') { Await ($target.TrySkipPreviousAsync()) ([bool]) | Out-Null }
                elseif ($cmd.cmd -eq 'seek') {
                    $ticks = [long]([double]$cmd.arg * 10000000.0)
                    Await ($target.TryChangePlaybackPositionAsync($ticks)) ([bool]) | Out-Null
                }
                elseif ($cmd.cmd -eq 'shuffle') {
                    $curS = [bool]$target.GetPlaybackInfo().IsShuffleActive
                    Await ($target.TryChangeShuffleActiveAsync(-not $curS)) ([bool]) | Out-Null
                }
                elseif ($cmd.cmd -eq 'repeat') {
                    $curR = $target.GetPlaybackInfo().AutoRepeatMode.ToString().ToUpper()
                    $nextR = switch ($curR) {
                        'NONE' { [Windows.Media.MediaPlaybackAutoRepeatMode]::List; break }
                        'LIST' { [Windows.Media.MediaPlaybackAutoRepeatMode]::Track; break }
                        default { [Windows.Media.MediaPlaybackAutoRepeatMode]::None; break }
                    }
                    Await ($target.TryChangeAutoRepeatModeAsync($nextR)) ([bool]) | Out-Null
                }
            }
            Emit-Snapshot $true
        } catch {}
    } else {
        if (-not $paused) { Emit-Snapshot $false }
    }
}
"""


class MediaModule(IslandModule):
    id = "media"
    name = "Now Playing"
    description = "Event-driven Windows SMTC media controls, album art tint, and session switcher."
    priority = 60
    default_enabled = True

    def __init__(self) -> None:
        super().__init__()
        self._signals = _MediaSignals()
        self._signals.snapshot_ready.connect(self._apply_snapshot)
        self._signals.fallback_notice.connect(self._show_fallback_notice)

        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._stop_event: Optional[asyncio.Event] = None
        self._stop_flag = threading.Event()
        self._ps_proc: Optional[subprocess.Popen[str]] = None
        self._winrt_pkg: str = ""
        self.backend_name: str = "Initializing"
        self._backend_detail: str = ""
        self._fallback_notified: bool = False
        self._manager = None
        self._sessions_by_id: dict[str, Any] = {}
        self._session_tokens: dict[str, list[tuple[str, Any]]] = {}
        self._selected_session_id: Optional[str] = None
        self._mgr_tokens: list[tuple[str, Any]] = []

        self._snapshot = MediaSnapshot()
        self._art_cache = ArtworkMemoryCache(capacity=24)
        self._art_retry_tasks: dict[ArtworkKey, Any] = {}
        self._app_icon_cache: dict[str, QImage] = {}
        self._icon_provider = QFileIconProvider()
        self._art_source = "placeholder"
        self._art_bytes_size = 0
        self._art_pixel_size = "none"
        self._art_diag_key: tuple[Any, ...] | None = None
        self._seeking = False
        self._island_visible = False
        self._island_state = "idle"
        self._media_page_visible = False
        self._paused = False
        self._music_visualizer_seed = 1
        self._music_fade_until = 0.0
        self._spectrum_bins: list[float] = []
        self._music_levels = [0.035] * 24
        self._last_anim_tick = time.monotonic()
        self._vinyl_angle = 0.0
        self._vinyl_velocity = 0.0
        self._smtc_available = False

        self._tick_timer = QTimer()
        self._tick_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._tick_timer.setInterval(33)
        self._tick_timer.timeout.connect(self._on_progress_tick)

        # Compact UI
        self._compact: Optional[QWidget] = None
        self._c_art: Optional[QLabel] = None

        # Expanded UI
        self._expanded: Optional[QWidget] = None
        self._e_session_box: Optional[QComboBox] = None
        self._e_art: Optional[QLabel] = None
        self._e_art_old: Optional[QLabel] = None
        self._e_visualizer: Optional[_MusicSpectrumWidget] = None
        self._art_fade_effect: Optional[QGraphicsOpacityEffect] = None
        self._art_fade_animation: Optional[QPropertyAnimation] = None
        self._e_title: Optional[_MarqueeLabel] = None
        self._e_artist: Optional[_MarqueeLabel] = None
        self._title_fade_effect: Optional[QGraphicsOpacityEffect] = None
        self._artist_fade_effect: Optional[QGraphicsOpacityEffect] = None
        self._title_fade_animation: Optional[QPropertyAnimation] = None
        self._artist_fade_animation: Optional[QPropertyAnimation] = None
        self._title_slide_animation: Optional[QVariantAnimation] = None
        self._artist_slide_animation: Optional[QVariantAnimation] = None
        self._progress_animation: Optional[QPropertyAnimation] = None
        self._play_fade_effect: Optional[QGraphicsOpacityEffect] = None
        self._play_fade_animation: Optional[QPropertyAnimation] = None
        self._e_app: Optional[_MarqueeLabel] = None
        self._e_app_icon: Optional[QLabel] = None
        self._e_pos_lbl: Optional[QLabel] = None
        self._e_dur_lbl: Optional[QLabel] = None
        self._e_seek: Optional[QSlider] = None
        self._e_shuffle: Optional[QPushButton] = None
        self._e_prev: Optional[QPushButton] = None
        self._e_play: Optional[QPushButton] = None
        self._e_next: Optional[QPushButton] = None
        self._e_repeat: Optional[QPushButton] = None
        self._updating_session_box = False
        self._session_choices: tuple[tuple[str, str], ...] = ()

    def status_reason(self) -> str:
        if self._backend_detail:
            return f"{self.backend_name}: {self._backend_detail}"
        return self.backend_name

    def start(self, ctx: ModuleContext) -> None:
        self.ctx = ctx
        self._stop_flag.clear()
        ctx.event_bus.subscribe("media_action", self._on_media_action)
        ctx.event_bus.subscribe("island_state_changed", self._on_island_state)
        ctx.event_bus.subscribe("island_paused", self._on_island_paused)
        ctx.event_bus.subscribe("current_page_changed", self._on_current_page_changed)
        ctx.event_bus.subscribe("visualizer_levels", self._on_visualizer_levels)
        ctx.event_bus.subscribe("theme_reloaded", self._on_theme_reloaded)

        self._thread = threading.Thread(
            target=self._run_worker,
            name="EdgeIsland-SMTC",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._tick_timer.stop()
        self._stop_flag.set()
        if self.ctx:
            self.ctx.event_bus.unsubscribe("media_action", self._on_media_action)
            self.ctx.event_bus.unsubscribe("island_state_changed", self._on_island_state)
            self.ctx.event_bus.unsubscribe("island_paused", self._on_island_paused)
            self.ctx.event_bus.unsubscribe("current_page_changed", self._on_current_page_changed)
            self.ctx.event_bus.unsubscribe("visualizer_levels", self._on_visualizer_levels)
            self.ctx.event_bus.unsubscribe("theme_reloaded", self._on_theme_reloaded)
            self.ctx.activity_manager.clear_source(self.id)

        if self._ps_proc is not None:
            try:
                if self._ps_proc.stdin:
                    self._ps_proc.stdin.write('{"cmd":"quit"}\n')
                    self._ps_proc.stdin.flush()
            except Exception:
                pass
            try:
                self._ps_proc.terminate()
            except Exception:
                pass
            self._ps_proc = None

        if self._loop and self._stop_event:
            try:
                self._loop.call_soon_threadsafe(self._stop_event.set)
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None

    def is_active(self) -> bool:
        return bool(self._snapshot.title) and self._snapshot.status in ("PLAYING", "PAUSED", "OPENED")

    def compact_view(self) -> Optional[QWidget]:
        if self._compact is None:
            w = QWidget()
            w.setObjectName("MediaCompactCircle")
            w.setProperty("compactCircle", True)
            w.setFixedSize(44, 44)
            lay = QVBoxLayout(w)
            lay.setContentsMargins(2, 2, 2, 2)
            lay.setSpacing(0)
            lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

            self._c_art = QLabel("")
            self._c_art.setFixedSize(40, 40)
            self._c_art.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._c_art.setCursor(Qt.CursorShape.PointingHandCursor)
            self._c_art.setToolTip("Open media controls")
            lay.addWidget(self._c_art, 0, Qt.AlignmentFlag.AlignCenter)
            self._compact = w
            self._sync_ui()
        return self._compact

    def expanded_view(self) -> Optional[QWidget]:
        if self._expanded is None:
            w = QWidget()
            root = QVBoxLayout(w)
            root.setContentsMargins(2, 0, 2, 0)
            root.setSpacing(0)

            # Top row: album art + track info + session switcher
            top = QHBoxLayout()
            top.setSpacing(10)

            self._e_art = QLabel("")
            self._e_art.setFixedSize(64, 64)
            self._e_art.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._e_art_old = QLabel(self._e_art)
            self._e_art_old.setGeometry(self._e_art.rect())
            self._e_art_old.hide()
            self._art_fade_effect = QGraphicsOpacityEffect(self._e_art_old)
            self._e_art_old.setGraphicsEffect(self._art_fade_effect)
            self._art_fade_animation = QPropertyAnimation(self._art_fade_effect, b"opacity", self._e_art_old)
            self._art_fade_animation.setDuration(200)
            self._art_fade_animation.setStartValue(1.0)
            self._art_fade_animation.setEndValue(0.0)
            self._art_fade_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._art_fade_animation.finished.connect(self._e_art_old.hide)
            info = QVBoxLayout()
            info.setSpacing(2)
            info.addStretch(1)

            meta_row = QHBoxLayout()
            self._e_app = _MarqueeLabel("Media")
            self._e_app.setProperty("muted", True)
            self._e_app.setMinimumWidth(0)
            self._e_app.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            self._e_app_icon = QLabel()
            self._e_app_icon.setFixedSize(16, 16)
            self._e_app_icon.hide()
            self._e_session_box = QComboBox()
            self._e_session_box.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            self._e_session_box.setFixedHeight(22)
            self._e_session_box.setStyleSheet("QComboBox { font-size: 11px; padding: 1px 6px; }")
            self._e_session_box.setAccessibleName("Media source")
            self._e_session_box.setToolTip("Switch active media source")
            self._e_session_box.currentIndexChanged.connect(self._on_session_selected)
            meta_row.addWidget(self._e_app_icon)
            meta_row.addWidget(self._e_app, 1)
            meta_row.addWidget(self._e_session_box, 1)

            self._e_title = _MarqueeLabel("Nothing playing")
            self._e_title.setObjectName("TrackTitle")
            # Keep the text column open even when every source control is hidden.
            self._e_title.setMinimumWidth(90)
            self._e_title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            tf = QFont()
            tf.setBold(True)
            tf.setFamilies([
                "Segoe UI Variable", "Segoe UI", "Nirmala UI", "Segoe UI Symbol", "Segoe UI Emoji"
            ])
            self._e_title.setFont(tf)
            self._title_fade_effect = QGraphicsOpacityEffect(self._e_title)
            self._title_fade_effect.setOpacity(1.0)
            self._e_title.setGraphicsEffect(self._title_fade_effect)
            self._title_fade_animation = QPropertyAnimation(self._title_fade_effect, b"opacity", self._e_title)
            self._title_fade_animation.setDuration(160)
            self._title_fade_animation.setStartValue(0.45)
            self._title_fade_animation.setEndValue(1.0)
            self._title_fade_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._title_slide_animation = QVariantAnimation(self._e_title)
            self._title_slide_animation.setDuration(160)
            self._title_slide_animation.setStartValue(4.0)
            self._title_slide_animation.setEndValue(0.0)
            self._title_slide_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._title_slide_animation.valueChanged.connect(self._e_title.set_slide_offset)

            self._e_artist = _MarqueeLabel("Play audio in Spotify, Chrome, VLC, etc.")
            self._e_artist.setProperty("muted", True)
            self._e_artist.setMinimumWidth(0)
            self._e_artist.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            artist_font = self._e_artist.font()
            artist_font.setFamilies([
                "Segoe UI Variable", "Segoe UI", "Nirmala UI", "Segoe UI Symbol", "Segoe UI Emoji"
            ])
            self._e_artist.setFont(artist_font)
            self._artist_fade_effect = QGraphicsOpacityEffect(self._e_artist)
            self._artist_fade_effect.setOpacity(1.0)
            self._e_artist.setGraphicsEffect(self._artist_fade_effect)
            self._artist_fade_animation = QPropertyAnimation(self._artist_fade_effect, b"opacity", self._e_artist)
            self._artist_fade_animation.setDuration(160)
            self._artist_fade_animation.setStartValue(0.45)
            self._artist_fade_animation.setEndValue(1.0)
            self._artist_fade_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._artist_slide_animation = QVariantAnimation(self._e_artist)
            self._artist_slide_animation.setDuration(160)
            self._artist_slide_animation.setStartValue(4.0)
            self._artist_slide_animation.setEndValue(0.0)
            self._artist_slide_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._artist_slide_animation.valueChanged.connect(self._e_artist.set_slide_offset)

            info.addLayout(meta_row)
            info.addWidget(self._e_title)
            info.addWidget(self._e_artist)
            info.addStretch(1)

            top.addWidget(self._e_art)
            top.addLayout(info, 1)
            self._e_visualizer = _MusicSpectrumWidget()
            self._e_visualizer.setToolTip("Animated playback spectrum")
            top.addWidget(
                self._e_visualizer,
                0,
                Qt.AlignmentFlag.AlignVCenter,
            )
            root.addLayout(top, 2)

            # Progress row
            prog = QHBoxLayout()
            prog.setSpacing(6)
            self._e_pos_lbl = QLabel("0:00")
            self._e_pos_lbl.setProperty("muted", True)
            self._e_pos_lbl.setFixedWidth(38)
            time_font = self._e_pos_lbl.font()
            time_font.setFamilies(["Consolas", "Cascadia Mono", "Segoe UI"])
            time_font.setFixedPitch(True)
            self._e_pos_lbl.setFont(time_font)

            self._e_seek = _ProgressSlider()
            self._e_seek.setRange(0, 1000)
            self._progress_animation = QPropertyAnimation(self._e_seek, b"value", self._e_seek)
            self._progress_animation.setDuration(160)
            self._progress_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._e_seek.sliderPressed.connect(self._begin_seek)
            self._e_seek.valueChanged.connect(self._preview_seek)
            self._e_seek.sliderReleased.connect(self._on_seek_released)

            self._e_dur_lbl = QLabel("0:00")
            self._e_dur_lbl.setProperty("muted", True)
            self._e_dur_lbl.setFixedWidth(38)
            self._e_dur_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self._e_dur_lbl.setFont(time_font)

            prog.addWidget(self._e_pos_lbl)
            prog.addWidget(self._e_seek, 1)
            prog.addWidget(self._e_dur_lbl)
            root.addLayout(prog, 1)

            # Transport controls
            ctrls = QHBoxLayout()
            ctrls.setSpacing(8)
            self._e_shuffle = _FeedbackButton()
            self._e_shuffle.setFixedSize(36, 32)
            self._e_shuffle.setCheckable(True)
            self._e_shuffle.setToolTip("Toggle shuffle")
            self._e_shuffle.clicked.connect(lambda: self._dispatch_control("shuffle"))

            self._e_prev = _FeedbackButton()
            self._e_prev.setFixedSize(36, 32)
            self._e_prev.setToolTip("Previous track")
            self._e_prev.clicked.connect(lambda: self._dispatch_control("prev"))

            self._e_play = _FeedbackButton()
            self._e_play.setFixedSize(64, 36)
            self._e_play.setIconSize(QSize(20, 20))
            self._e_play.setProperty("primary", True)
            self._e_play.setToolTip("Play / Pause")
            self._e_play.clicked.connect(lambda: self._dispatch_control("play_pause"))
            self._play_fade_effect = QGraphicsOpacityEffect(self._e_play)
            self._play_fade_effect.setOpacity(1.0)
            self._e_play.setGraphicsEffect(self._play_fade_effect)
            self._play_fade_animation = QPropertyAnimation(self._play_fade_effect, b"opacity", self._e_play)
            self._play_fade_animation.setDuration(140)
            self._play_fade_animation.setStartValue(0.55)
            self._play_fade_animation.setEndValue(1.0)
            self._play_fade_animation.setEasingCurve(QEasingCurve.Type.OutCubic)

            self._e_next = _FeedbackButton()
            self._e_next.setFixedSize(36, 32)
            self._e_next.setToolTip("Next track")
            self._e_next.clicked.connect(lambda: self._dispatch_control("next"))

            self._e_repeat = _FeedbackButton()
            self._e_repeat.setFixedSize(36, 32)
            self._e_repeat.setCheckable(True)
            self._e_repeat.setToolTip("Cycle repeat mode")
            self._e_repeat.clicked.connect(lambda: self._dispatch_control("repeat"))

            for control in (self._e_shuffle, self._e_prev, self._e_play, self._e_next, self._e_repeat):
                control.setAccessibleName(control.toolTip())
            ctrls.addStretch(1)
            ctrls.addWidget(self._e_shuffle)
            ctrls.addWidget(self._e_prev)
            ctrls.addWidget(self._e_play)
            ctrls.addWidget(self._e_next)
            ctrls.addWidget(self._e_repeat)
            ctrls.addStretch(1)
            root.addLayout(ctrls, 1)

            self._expanded = w
        self._sync_ui()
        return self._expanded

    def _run_worker(self) -> None:
        # 1) Try native Python WinRT packages (`winrt-*` then `winsdk`)
        errors: list[str] = []
        for pkg in ("winrt", "winsdk"):
            if self._stop_flag.is_set():
                return
            ok, reason = self._run_winrt_loop(pkg)
            if ok:
                return
            if reason:
                errors.append(f"{pkg}: {reason}")

        # 2) Try long-lived hidden signed powershell.exe helper via WindowsRuntime AsTask
        if not self._stop_flag.is_set():
            ok, reason = self._run_powershell_helper()
            if ok:
                return
            if reason:
                errors.append(f"powershell: {reason}")

        # 3) Fall back cleanly to Win32 media keys + single one-time notice
        self.backend_name = "win32-keys"
        self._backend_detail = "; ".join(errors) if errors else "SMTC unavailable"
        self._smtc_available = False
        log.warning("All SMTC backends unavailable (%s); using Win32 media-key fallback", self._backend_detail)
        self._signals.snapshot_ready.emit(
            MediaSnapshot(
                app_name="Media Keys",
                title="",
                artist="Win32 media-key fallback active",
                status="CLOSED",
                can_play_pause=True,
                can_next=True,
                can_prev=True,
            )
        )
        self._signals.fallback_notice.emit(self._backend_detail)

    def _run_winrt_loop(self, pkg: str) -> tuple[bool, str]:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._stop_event = asyncio.Event()
        try:
            return loop.run_until_complete(self._async_main(pkg))
        except Exception as exc:
            return False, str(exc)
        finally:
            loop.close()
            self._loop = None

    async def _async_main(self, pkg: str) -> tuple[bool, str]:
        try:
            import importlib

            ctrl_mod = importlib.import_module(f"{pkg}.windows.media.control")
            SM = ctrl_mod.GlobalSystemMediaTransportControlsSessionManager
            self._manager = await SM.request_async()
        except Exception as exc:
            return False, str(exc)

        self._winrt_pkg = pkg
        self.backend_name = pkg
        self._backend_detail = "Native WinRT SMTC"
        self._smtc_available = True
        log.info("Media module connected via '%s' SMTC backend", pkg)

        loop = asyncio.get_running_loop()

        def _schedule_refresh(*_args) -> None:
            loop.call_soon_threadsafe(lambda: asyncio.create_task(self._refresh_sessions()))

        self._mgr_tokens.append(
            ("sessions", self._manager.add_sessions_changed(_schedule_refresh))
        )
        self._mgr_tokens.append(
            ("current", self._manager.add_current_session_changed(_schedule_refresh))
        )

        await self._refresh_sessions()
        assert self._stop_event is not None
        await self._stop_event.wait()

        for task in self._art_retry_tasks.values():
            task.cancel()
        self._art_retry_tasks.clear()

        # Cleanup WinRT handlers
        for sid, toks in list(self._session_tokens.items()):
            sess = self._sessions_by_id.get(sid)
            if sess is not None:
                self._detach_session_handlers(sess, toks)
        self._session_tokens.clear()

        for kind, tok in self._mgr_tokens:
            try:
                if kind == "sessions":
                    self._manager.remove_sessions_changed(tok)
                else:
                    self._manager.remove_current_session_changed(tok)
            except Exception:
                pass
        self._mgr_tokens.clear()
        return True, ""

    def _run_powershell_helper(self) -> tuple[bool, str]:
        enc = base64.b64encode(_PS_SMTC_HELPER.encode("utf-16-le")).decode("ascii")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        try:
            proc = subprocess.Popen(
                [
                    "powershell.exe",
                    "-NoLogo",
                    "-NoProfile",
                    "-NonInteractive",
                    "-OutputFormat",
                    "Text",
                    "-EncodedCommand",
                    enc,
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=flags,
            )
        except Exception as exc:
            return False, str(exc)

        self._ps_proc = proc
        first_line = proc.stdout.readline() if proc.stdout else ""
        try:
            hello = json.loads(first_line) if first_line.strip() else {}
        except Exception:
            hello = {}
        if not hello.get("ok"):
            reason = str(hello.get("reason") or (proc.stderr.read() if proc.stderr else "") or "helper exited").strip()
            try:
                proc.terminate()
            except Exception:
                pass
            self._ps_proc = None
            return False, reason[:140]

        self.backend_name = "powershell-winrt"
        self._backend_detail = f"Signed PowerShell ({hello.get('mode', 'FullLanguage')})"
        self._smtc_available = True
        log.info("Media module connected via signed powershell.exe WindowsRuntime helper")

        assert proc.stdout is not None
        pending_art: dict[str, Any] | None = None
        pending_chunks: list[str] = []
        for raw_line in proc.stdout:
            if self._stop_flag.is_set():
                break
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception:
                continue
            event = msg.get("event")
            if event == "snap":
                if pending_art is not None:
                    self._emit_powershell_snapshot(pending_art, None)
                    pending_art = None
                    pending_chunks = []
                if msg.get("empty"):
                    self._signals.snapshot_ready.emit(MediaSnapshot())
                    continue
                if int(msg.get("art_chunk_count", 0) or 0) > 0:
                    pending_art = msg
                    pending_chunks = []
                else:
                    self._emit_powershell_snapshot(msg, None)
            elif event == "art_chunk" and pending_art is not None:
                if str(msg.get("key", "")) == str(pending_art.get("art_key", "")):
                    pending_chunks.append(str(msg.get("data", "")))
                    expected = int(pending_art.get("art_chunk_count", 0) or 0)
                    if len(pending_chunks) == expected:
                        art_bytes: Optional[bytes] = None
                        try:
                            declared = int(pending_art.get("art_byte_count", 0) or 0)
                            art_bytes = decode_thumbnail_chunks(pending_chunks, declared)
                        except (ValueError, TypeError):
                            log.warning("PowerShell thumbnail base64 decoding failed")
                        self._emit_powershell_snapshot(pending_art, art_bytes)
                        pending_art = None
                        pending_chunks = []

        if pending_art is not None:
            self._emit_powershell_snapshot(pending_art, None)

        rc = proc.wait()
        self._ps_proc = None
        if not self._stop_flag.is_set():
            return False, f"PowerShell helper terminated (rc={rc})"
        return True, ""

    def _emit_powershell_snapshot(
        self, msg: dict[str, Any], art_bytes: Optional[bytes]
    ) -> None:
        aumid = str(msg.get("aumid", ""))
        title = str(msg.get("title", ""))
        artist = str(msg.get("artist", ""))
        album = str(msg.get("album", ""))
        status_name = str(msg.get("status", "CLOSED"))
        sessions_list = [
            (str(s), _friendly_app_name(str(s))) for s in msg.get("sessions", [])
        ]
        self._signals.snapshot_ready.emit(
            MediaSnapshot(
                session_id=str(msg.get("sid", "")),
                app_id=aumid,
                app_name=_friendly_app_name(aumid),
                title=title,
                artist=artist,
                album=album,
                status=status_name,
                is_playing=(status_name == "PLAYING"),
                position_sec=float(msg.get("pos", 0.0) or 0.0),
                duration_sec=float(msg.get("dur", 0.0) or 0.0),
                can_play_pause=bool(msg.get("can_pp", False)),
                can_next=bool(msg.get("can_next", False)),
                can_prev=bool(msg.get("can_prev", False)),
                can_seek=bool(msg.get("can_seek", False)),
                can_shuffle=bool(msg.get("can_shuf", False)),
                can_repeat=bool(msg.get("can_rep", False)),
                shuffle=bool(msg.get("shuf", False)),
                repeat_mode=str(msg.get("rep", "NONE")),
                art_key=artwork_key(aumid, title, artist, album),
                art_bytes=art_bytes,
                updated_mono=time.monotonic(),
                available_sessions=sessions_list,
            )
        )

    def _show_fallback_notice(self, _detail: str) -> None:
        if self._fallback_notified or not self.ctx:
            return
        self._fallback_notified = True
        self.ctx.activity_manager.push(
            Activity(
                id="media_fallback_notice",
                source=self.id,
                priority=55,
                title="Media Keys Mode",
                subtitle="SMTC unavailable; using keyboard controls",
                duration_ms=4200,
            )
        )

    def _attach_session_handlers(self, sid: str, session: Any) -> None:
        if sid in self._session_tokens or self._loop is None:
            return
        loop = self._loop

        def _on_change(*_args) -> None:
            loop.call_soon_threadsafe(lambda: asyncio.create_task(self._emit_snapshot()))

        toks = [
            ("media", session.add_media_properties_changed(_on_change)),
            ("playback", session.add_playback_info_changed(_on_change)),
            ("timeline", session.add_timeline_properties_changed(_on_change)),
        ]
        self._session_tokens[sid] = toks

    @staticmethod
    def _detach_session_handlers(session: Any, toks: list[tuple[str, Any]]) -> None:
        for kind, tok in toks:
            try:
                if kind == "media":
                    session.remove_media_properties_changed(tok)
                elif kind == "playback":
                    session.remove_playback_info_changed(tok)
                elif kind == "timeline":
                    session.remove_timeline_properties_changed(tok)
            except Exception:
                pass

    async def _refresh_sessions(self) -> None:
        if self._manager is None:
            return
        sessions = list(self._manager.get_sessions())
        new_map: dict[str, Any] = {}
        for idx, s in enumerate(sessions):
            aumid = s.source_app_user_model_id or f"session_{idx}"
            sid = f"{aumid}#{idx}" if aumid in new_map else aumid
            new_map[sid] = s
            if sid not in self._sessions_by_id:
                self._attach_session_handlers(sid, s)

        for old_sid, old_sess in list(self._sessions_by_id.items()):
            if old_sid not in new_map:
                toks = self._session_tokens.pop(old_sid, [])
                self._detach_session_handlers(old_sess, toks)

        self._sessions_by_id = new_map
        if self._selected_session_id not in self._sessions_by_id:
            cur = self._manager.get_current_session()
            if cur is not None:
                cur_aumid = cur.source_app_user_model_id or ""
                self._selected_session_id = next(
                    (k for k in new_map if k.startswith(cur_aumid)),
                    next(iter(new_map), None),
                )
            else:
                self._selected_session_id = next(iter(new_map), None)

        await self._emit_snapshot()

    async def _emit_snapshot(self) -> None:
        if not self._sessions_by_id or self._selected_session_id not in self._sessions_by_id:
            self._signals.snapshot_ready.emit(MediaSnapshot())
            return

        sid = self._selected_session_id
        session = self._sessions_by_id[sid]
        aumid = session.source_app_user_model_id or sid
        app_name = _friendly_app_name(aumid)

        info = session.get_playback_info()
        tl = session.get_timeline_properties()
        try:
            props = await session.try_get_media_properties_async()
        except Exception:
            props = None

        status_name = info.playback_status.name if info and info.playback_status else "CLOSED"
        controls = info.controls if info else None

        title = (props.title or "").strip() if props else ""
        artist = (props.artist or "").strip() if props else ""
        album = (props.album_title or "").strip() if props else ""

        art_key = artwork_key(aumid, title, artist, album)
        art_bytes: Optional[bytes] = None
        if props and props.thumbnail and (title or artist):
            art_bytes = await self._read_thumbnail(props.thumbnail)

        pos_sec = max(0.0, tl.position.total_seconds()) if tl and tl.position else 0.0
        end_sec = max(0.0, tl.end_time.total_seconds()) if tl and tl.end_time else 0.0
        repeat_mode = info.auto_repeat_mode.name if info and info.auto_repeat_mode else "NONE"

        available = [(k, _friendly_app_name(k)) for k in self._sessions_by_id.keys()]
        snap = MediaSnapshot(
            session_id=sid,
            app_id=aumid,
            app_name=app_name,
            title=title,
            artist=artist,
            album=album,
            status=status_name,
            is_playing=(status_name == "PLAYING"),
            position_sec=pos_sec,
            duration_sec=end_sec,
            can_play_pause=bool(controls and (controls.is_play_pause_toggle_enabled or controls.is_play_enabled or controls.is_pause_enabled)),
            can_next=bool(controls and controls.is_next_enabled),
            can_prev=bool(controls and controls.is_previous_enabled),
            can_seek=bool(controls and controls.is_playback_position_enabled and end_sec > 0),
            can_shuffle=bool(controls and controls.is_shuffle_enabled),
            can_repeat=bool(controls and controls.is_repeat_enabled),
            shuffle=bool(info and info.is_shuffle_active),
            repeat_mode=repeat_mode,
            art_key=art_key,
            art_bytes=art_bytes,
            updated_mono=time.monotonic(),
            available_sessions=available,
        )
        self._signals.snapshot_ready.emit(snap)

        if props and (title or artist) and art_key not in self._art_retry_tasks:
            validation = validate_thumbnail(art_bytes) if art_bytes else None
            if validation is None or validation.image is None:
                task = asyncio.create_task(self._retry_artwork(sid, art_key, snap))
                self._art_retry_tasks[art_key] = task

    async def _retry_artwork(
        self,
        session_id: str,
        key: ArtworkKey,
        base_snapshot: MediaSnapshot,
        app_icon: QImage | None = None,
    ) -> None:
        """Re-fetch properties after common browser artwork publication delays."""
        try:
            retry_started = time.monotonic()
            for retry_at in (0.3, 1.0, 2.5):
                remaining = retry_at - (time.monotonic() - retry_started)
                if remaining > 0:
                    await asyncio.sleep(remaining)
                if self._stop_flag.is_set() or self._selected_session_id != session_id:
                    return
                session = self._sessions_by_id.get(session_id)
                if session is None:
                    return
                try:
                    props = await session.try_get_media_properties_async()
                except Exception:
                    props = None
                title = (props.title or "").strip() if props else ""
                artist = (props.artist or "").strip() if props else ""
                album = (props.album_title or "").strip() if props else ""
                if artwork_key(base_snapshot.app_id, title, artist, album) != key:
                    return
                if not props or not props.thumbnail:
                    continue
                image_bytes = await self._read_thumbnail(props.thumbnail)
                if image_bytes:
                    if validate_thumbnail(image_bytes, app_icon=app_icon).image is None:
                        continue
                    refreshed = MediaSnapshot(**{
                        **base_snapshot.__dict__,
                        "art_bytes": image_bytes,
                        "updated_mono": time.monotonic(),
                    })
                    self._signals.snapshot_ready.emit(refreshed)
                    return
        finally:
            self._art_retry_tasks.pop(key, None)

    def _schedule_artwork_retry(self, snap: MediaSnapshot, app_icon: QImage) -> None:
        """Retry browser metadata after rejecting a transient app-icon thumbnail."""
        loop = self._loop
        if (
            loop is None
            or not loop.is_running()
            or not snap.session_id
            or not snap.art_key
            or snap.art_key in self._art_retry_tasks
        ):
            return
        retry = self._retry_artwork(
            snap.session_id,
            snap.art_key,
            snap,
            QImage(app_icon),
        )
        try:
            self._art_retry_tasks[snap.art_key] = asyncio.run_coroutine_threadsafe(retry, loop)
        except RuntimeError:
            retry.close()
            log.debug("Could not schedule a delayed media-art retry", exc_info=True)

    async def _read_thumbnail(self, thumb_ref: Any) -> Optional[bytes]:
        import importlib

        streams_mod = importlib.import_module(f"{self._winrt_pkg or 'winrt'}.windows.storage.streams")
        DataReader = streams_mod.DataReader

        try:
            stream = await thumb_ref.open_read_async()
            size = int(stream.size)
            if size <= 0 or size > 5 * 1024 * 1024:
                stream.close()
                return None
            reader = DataReader(stream.get_input_stream_at(0))
            loaded = await reader.load_async(size)
            buf = bytearray(loaded)
            reader.read_bytes(buf)
            reader.close()
            stream.close()
            return bytes(buf)
        except Exception:
            log.debug("Could not read SMTC thumbnail", exc_info=True)
            return None

    def _apply_snapshot(self, snap: MediaSnapshot) -> None:
        track_changed = snap.art_key != self._snapshot.art_key
        previous_progress = self._e_seek.value() if track_changed and self._e_seek else None
        play_state_changed = snap.is_playing != self._snapshot.is_playing
        if track_changed:
            self._music_visualizer_seed = sum(
                ord(char) for value in snap.art_key for char in value
            ) or 1
            self._art_source = "placeholder"
            self._art_bytes_size = 0
            self._art_pixel_size = "none"
        animate_track_change = (
            track_changed
            and bool(self._snapshot.title)
            and bool(snap.title)
            and self._animations_enabled()
            and self._island_state == "expanded"
            and self._media_page_visible
            and self._island_visible
        )
        if animate_track_change and self._e_art and self._e_art_old and self._art_fade_effect:
            previous = self._e_art.pixmap()
            if previous is not None and not previous.isNull():
                self._e_art_old.setGeometry(self._e_art.rect())
                self._e_art_old.setPixmap(QPixmap(previous))
                self._art_fade_effect.setOpacity(1.0)
                self._e_art_old.show()
                self._e_art_old.raise_()
        if self._snapshot.is_playing and not snap.is_playing:
            self._music_fade_until = time.monotonic() + 0.25
        if snap.art_bytes and snap.art_key:
            icon = self._app_icon_image(snap)
            result = validate_thumbnail(snap.art_bytes, app_icon=icon)
            raw_image = result.image if result.image is not None else QImage.fromData(snap.art_bytes)
            self._art_bytes_size = len(snap.art_bytes)
            self._art_pixel_size = (
                f"{raw_image.width()}x{raw_image.height()}" if not raw_image.isNull() else "decode-failed"
            )
            if result.image is not None:
                self._art_cache.put(snap.art_key, result.image)
                self._art_source = "smtc"
                if self._ps_proc is not None:
                    self._send_ps_cmd({
                        "cmd": "art_ok",
                        "key": "|".join((snap.app_id, snap.title, snap.artist, snap.album)),
                    })
            else:
                if result.reason == "source-app-icon":
                    # A previous retry or backend may have cached the browser
                    # icon for this exact track. Never keep that stale entry.
                    self._art_cache.discard(snap.art_key)
                    self._schedule_artwork_retry(snap, icon)
                self._art_source = "smtc" if self._art_cache.get(snap.art_key) else "placeholder"
                log.warning(
                    "Rejected SMTC thumbnail: backend=%s app_id=%s title=%r bytes=%d pixels=%s reason=%s",
                    self.backend_name,
                    snap.app_id,
                    snap.title,
                    len(snap.art_bytes),
                    self._art_pixel_size,
                    result.reason,
                )
        else:
            cached = self._art_cache.get(snap.art_key)
            self._art_source = "smtc" if cached is not None else "placeholder"

        diagnostic_key = (
            snap.app_id, snap.title, snap.artist, snap.album, self.backend_name,
            self._art_source, self._art_bytes_size, self._art_pixel_size,
        )
        if diagnostic_key != self._art_diag_key:
            self._art_diag_key = diagnostic_key
            log.info(
                "Artwork diagnostic: backend=%s app_id=%s source=%s thumbnail_bytes=%d pixel_size=%s draw_path=%s title=%r",
                self.backend_name,
                snap.app_id or "unknown",
                self._art_source,
                self._art_bytes_size,
                self._art_pixel_size,
                "session-thumbnail" if self._art_source == "smtc" else "placeholder-tile",
                snap.title,
            )

        self._snapshot = snap
        self._sync_ui()
        if animate_track_change:
            for effect, animation in (
                (self._art_fade_effect, self._art_fade_animation),
                (self._title_fade_effect, self._title_fade_animation),
                (self._artist_fade_effect, self._artist_fade_animation),
            ):
                if effect and animation:
                    animation.stop()
                    effect.setOpacity(float(animation.startValue()))
                    animation.start()
            for animation in (self._title_slide_animation, self._artist_slide_animation):
                if animation:
                    animation.stop()
                    animation.start()
        if (
            animate_track_change
            and previous_progress is not None
            and self._progress_animation is not None
            and self._e_seek is not None
            and not self._seeking
            and self._animations_enabled()
        ):
            target_progress = (
                int(max(0.0, min(1.0, snap.position_sec / snap.duration_sec)) * 1000)
                if snap.duration_sec > 0
                else 0
            )
            self._progress_animation.stop()
            self._progress_animation.setStartValue(previous_progress)
            self._progress_animation.setEndValue(target_progress)
            self._progress_animation.start()
        if play_state_changed and self._animations_enabled() and self._play_fade_animation and self._e_play.isVisible():
            self._play_fade_animation.stop()
            self._play_fade_effect.setOpacity(float(self._play_fade_animation.startValue()))
            self._play_fade_animation.start()
        self._update_tick_timer()

        if self.ctx:
            self.ctx.event_bus.emit("media_updated", snap)

            if snap.title and snap.status in ("PLAYING", "PAUSED"):
                self.ctx.activity_manager.push(
                    Activity(
                        id="media_now_playing",
                        source=self.id,
                        priority=self.priority,
                        title=snap.title,
                        subtitle=snap.artist or snap.app_name,
                        compact_widget=self.compact_view(),
                        duration_ms=0,
                    )
                )
            else:
                self.ctx.activity_manager.remove("media_now_playing")

    def diagnostics_summary(self) -> str:
        """Describe the current artwork source and SMTC thumbnail dimensions."""
        snap = self._snapshot
        return (
            f"backend={self.backend_name}; artwork={self._art_source}; "
            f"thumbnail={self._art_pixel_size} ({self._art_bytes_size} bytes); "
            f"app={snap.app_name or 'unknown'}; title={snap.title or 'none'}"
        )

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
    def _record_cover(size: int, radius: int, colors: tuple[str, str], dpr: float) -> QPixmap:
        """Fallback cover drawn once per scale and palette, including on the compact circle."""
        pixels = round(size * dpr)
        art = QPixmap(pixels, pixels)
        art.setDevicePixelRatio(dpr)
        art.fill(Qt.GlobalColor.transparent)
        p = QPainter(art)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        a, b = map(QColor, colors)
        base = QLinearGradient(0, 0, size, size)
        base.setColorAt(0, a.lighter(108))
        base.setColorAt(1, b)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(base)
        p.drawRoundedRect(QRectF(0, 0, size, size), radius, radius)
        p.translate(size/2, size/2)
        p.scale(size/64, size/64)
        vinyl = QLinearGradient(-23, -22, 23, 22)
        for pos, color in ((0, "#151025"), (0.24, "#493C64"), (0.51, "#100B1E"),
                           (0.76, "#342840"), (1, "#100A1C")):
            vinyl.setColorAt(pos, QColor(color))
        p.setBrush(vinyl)
        p.drawEllipse(QRectF(-26, -26, 52, 52))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 36), 0.6))
        for r in (13, 16, 19, 22, 25):
            p.drawEllipse(QRectF(-r, -r, r*2, r*2))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(b)
        p.drawEllipse(QRectF(-9, -9, 18, 18))
        p.setBrush(QColor("#151025"))
        p.drawEllipse(QRectF(-2, -2, 4, 4))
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
            label.setPixmap(self._record_cover(size, radius, colors, label.devicePixelRatioF()))

    def _animations_enabled(self) -> bool:
        media = self.settings()
        reduce_motion = str(self.ctx.config.get("animation", "reduce_motion", default="auto")) if self.ctx else "auto"
        return bool(media.get("animations", True)) and reduce_motion != "on" and not (
            reduce_motion == "auto" and system_reduced_motion()
        )

    def _equalizer_enabled(self) -> bool:
        return bool(self.settings().get("equalizer", True))

    def _visualizer_enabled(self) -> bool:
        if not self.ctx:
            return False
        enabled = self.ctx.config.get("modules", "enabled", default=[])
        return isinstance(enabled, list) and "visualizer" in enabled

    def _on_current_page_changed(self, _event: str, page_id: Any) -> None:
        self._media_page_visible = str(page_id) == self.id
        self._island_visible = not self._paused and (
            self._island_state == "compact"
            or (self._island_state == "expanded" and self._media_page_visible)
        )
        self._update_tick_timer()

    def _on_visualizer_levels(self, _event: str, levels: Any) -> None:
        if isinstance(levels, (list, tuple)):
            values: list[float] = []
            for raw_value in levels[:32]:
                try:
                    value = float(raw_value)
                except (TypeError, ValueError, OverflowError):
                    continue
                if math.isfinite(value):
                    values.append(max(0.035, min(1.0, value)))
            self._spectrum_bins = values

    def _music_visualizer_targets(self, now: float, active: bool) -> list[float]:
        count = len(self._music_levels)
        if not active:
            return [0.035] * count

        if self._visualizer_enabled() and self._spectrum_bins:
            source = self._spectrum_bins
            if len(source) == 1:
                return [source[0]] * count
            return [
                source[round(index * (len(source) - 1) / (count - 1))]
                for index in range(count)
            ]

        phase = (self._music_visualizer_seed % 97) * 0.071
        center = (count - 1) / 2.0
        targets: list[float] = []
        for index in range(count):
            distance = abs(index - center) / max(1.0, center)
            envelope = 0.28 + 0.72 * (1.0 - distance)
            pulse = 0.5 + 0.5 * math.sin(now * 2.25 - distance * 5.4 + phase)
            detail = 0.5 + 0.5 * math.sin(now * 4.1 - distance * 11.0 + phase * 0.7)
            targets.append(0.06 + 0.82 * (0.67 * pulse + 0.33 * detail) * envelope)
        return targets

    def _update_tick_timer(self) -> None:
        now = time.monotonic()
        media_view_visible = (
            self._island_visible
            and self._island_state == "expanded"
            and self._media_page_visible
        )
        is_playing_visible = self._snapshot.is_playing and media_view_visible
        for label in (self._e_title, self._e_artist):
            if label is not None:
                label.set_active(media_view_visible and self._animations_enabled())
        has_pause_easing = media_view_visible and self._animations_enabled() and (
            now < self._music_fade_until or self._vinyl_velocity > 1.0
        )
        should_run = is_playing_visible or (self._island_visible and has_pause_easing)
        if should_run:
            moving = self._equalizer_enabled() or self.settings().get("art_style") == "vinyl" or has_pause_easing
            interval = 20 if self._animations_enabled() and moving else 250
            if self._tick_timer.interval() != interval:
                self._tick_timer.setInterval(interval)
            if not self._tick_timer.isActive():
                self._last_anim_tick = now
                self._tick_timer.start()
        elif self._tick_timer.isActive():
            self._tick_timer.stop()

    def _on_progress_tick(self) -> None:
        now = time.monotonic()
        elapsed = min(0.1, max(0.0, now - self._last_anim_tick))
        self._last_anim_tick = now
        s = self._snapshot
        animated = self._animations_enabled()
        media_view_visible = (
            self._island_visible
            and self._island_state == "expanded"
            and self._media_page_visible
        )
        playing = s.is_playing and media_view_visible and animated

        progress_animating = self._progress_animation and self._progress_animation.state() == QPropertyAnimation.State.Running
        if s.is_playing and media_view_visible and not self._seeking and not progress_animating:
            position = min(s.duration_sec, s.position_sec + max(0.0, now - s.updated_mono)) if s.duration_sec > 0 else s.position_sec + max(0.0, now - s.updated_mono)
            if self._e_pos_lbl and s.duration_sec > 0:
                self._e_pos_lbl.setText(_format_duration(position))
            if self._e_seek and s.duration_sec > 0:
                self._e_seek.blockSignals(True)
                self._e_seek.setValue(int((position / s.duration_sec) * 1000))
                self._e_seek.blockSignals(False)

        accent = str(self.ctx.theme.data.get("accent", "currentColor")) if self.ctx else "currentColor"
        spectrum_active = playing and self._equalizer_enabled()
        if self._e_visualizer is not None and (spectrum_active or now < self._music_fade_until):
            spectrum_targets = self._music_visualizer_targets(now, spectrum_active)
            spectrum_duration = 0.16 if spectrum_active else 0.26
            self._music_levels = [
                ease_bar_value(current, target, elapsed, spectrum_duration)
                for current, target in zip(self._music_levels, spectrum_targets)
            ]
            self._e_visualizer.set_levels(
                self._music_levels,
                accent,
                spectrum_active,
            )

        vinyl_enabled = str(self.settings().get("art_style", "square")) == "vinyl"
        target_velocity = 60.0 if vinyl_enabled and playing else 0.0
        if animated:
            self._vinyl_velocity = ease_bar_value(self._vinyl_velocity, target_velocity, elapsed, 0.25)
            self._vinyl_angle = (self._vinyl_angle + self._vinyl_velocity * elapsed) % 360.0
            if vinyl_enabled and self._e_art and self._island_visible:
                image = self._art_cache.get(self._snapshot.art_key)
                muted = str(self.ctx.theme.data.get("text_secondary", "currentColor")) if self.ctx else "currentColor"
                self._set_art_tile(self._e_art, image, 64, 32, muted, vinyl=True)
        else:
            self._vinyl_velocity = 0.0
        if not playing:
            self._update_tick_timer()

    def _on_theme_reloaded(self, _event: str, _data: Any) -> None:
        self._sync_ui()

    def on_event(self, event: str, _data: Any) -> None:
        if event == "config_reloaded":
            self._sync_ui()
            self._update_tick_timer()

    def _sync_ui(self) -> None:
        s = self._snapshot
        theme = self.ctx.theme.page_data(self.id) if self.ctx else {}
        fg = str(theme.get("text_primary", "currentColor"))
        muted = str(theme.get("text_secondary", "currentColor"))
        accent = str(theme.get("accent", "currentColor"))
        track_color = str(theme.get("border", "currentColor"))
        image = self._art_cache.get(s.art_key)

        if self._compact is not None:
            self._set_art_tile(self._c_art, image, 40, 20, muted)
            tooltip = "Open media controls"
            if s.title:
                tooltip = f"{s.title} — {s.artist}" if s.artist else s.title
                tooltip += " · Hover or click to expand"
            self._c_art.setToolTip(tooltip)

        if self._expanded is not None:
            for button in (
                self._e_shuffle,
                self._e_prev,
                self._e_play,
                self._e_next,
                self._e_repeat,
            ):
                if button:
                    button.set_animations_enabled(self._animations_enabled())
            end = self.ctx.theme.page_accents(self.id)[1] if self.ctx else accent
            self._e_seek.set_theme_colors(track_color, accent, end)
            art_style = str(self.settings().get("art_style", "square"))
            self._set_art_tile(self._e_art, image, 64, 32 if art_style == "vinyl" else 12, muted, vinyl=art_style == "vinyl")
            if self._e_visualizer is not None:
                self._e_visualizer.end_color = QColor(end)
                self._e_visualizer.setVisible(bool(s.title) and self._equalizer_enabled())
                spectrum_active = (
                    s.is_playing
                    and self._island_visible
                    and self._island_state == "expanded"
                    and self._media_page_visible
                    and self._animations_enabled()
                    and self._equalizer_enabled()
                )
                self._e_visualizer.set_levels(
                    self._music_levels,
                    accent,
                    spectrum_active,
                )
            self._e_app.set_marquee_text(s.app_name or "Media")
            self._e_app.setVisible(bool(s.app_name) and len(s.available_sessions) <= 1)
            self._e_app.setToolTip(s.app_id or s.app_name or "Media source")
            source_icon = self._app_icon_image(s)
            if source_icon.isNull():
                self._e_app_icon.hide()
            else:
                self._e_app_icon.setPixmap(QPixmap.fromImage(source_icon).scaled(
                    16,
                    16,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                ))
                self._e_app_icon.setToolTip("Source application")
                self._e_app_icon.show()

            full_title = s.title or "Ready to play"
            exp_width = int(self.ctx.config.get("sizes", "expanded_width", default=464)) if self.ctx else 464
            self._e_title.set_marquee_text(full_title)
            self._e_title.setToolTip(full_title)
            second_width = self._e_artist.width() or max(80, exp_width - 64 - 44)
            sub = choose_artist_album_text(
                s.artist,
                s.album,
                lambda text: self._e_artist.fontMetrics().horizontalAdvance(text),
                second_width,
            )
            line = sub or ("Start a song or video in your favorite app" if not s.title else "")
            self._e_artist.set_marquee_text(line)
            self._e_artist.setToolTip(sub)
            marquee_active = (
                self._island_visible
                and self._island_state == "expanded"
                and self._media_page_visible
                and self._animations_enabled()
            )
            self._e_title.set_active(marquee_active)
            self._e_artist.set_active(marquee_active)

            self._e_play.setIcon(make_icon("pause" if s.is_playing else "play", contrast_text_for(accent), 20))
            self._e_play.setAccessibleName("Pause" if s.is_playing else "Play")
            self._e_prev.setIcon(make_icon("prev", fg, 16))
            self._e_next.setIcon(make_icon("next", fg, 16))
            self._e_shuffle.setIcon(make_icon("shuffle", accent if s.shuffle else fg, 16))
            rep_name = "repeat_one" if s.repeat_mode == "TRACK" else "repeat"
            repeating = s.repeat_mode in ("TRACK", "LIST")
            self._e_repeat.setIcon(make_icon(rep_name, accent if repeating else fg, 16))

            self._e_play.setEnabled(s.can_play_pause or bool(s.session_id) or not self._smtc_available)
            self._e_next.setEnabled(s.can_next or not self._smtc_available)
            self._e_prev.setEnabled(s.can_prev or not self._smtc_available)
            self._e_shuffle.setEnabled(s.can_shuffle)
            self._e_repeat.setEnabled(s.can_repeat)
            self._e_shuffle.setChecked(bool(s.shuffle))
            self._e_repeat.setChecked(repeating)
            repeat_label = {"TRACK": "one", "LIST": "all"}.get(s.repeat_mode, "off")
            self._e_repeat.setToolTip(f"Repeat {repeat_label}")

            self._e_seek.setEnabled(s.can_seek and s.duration_sec > 0)
            self._e_dur_lbl.setText(_format_duration(s.duration_sec))
            if not self._seeking:
                self._e_pos_lbl.setText(_format_duration(s.position_sec))
            if s.duration_sec > 0 and not self._seeking:
                self._e_seek.blockSignals(True)
                self._e_seek.setValue(int((s.position_sec / s.duration_sec) * 1000))
                self._e_seek.blockSignals(False)
            elif s.duration_sec <= 0:
                self._e_seek.setValue(0)

            self._updating_session_box = True
            try:
                choices = tuple(s.available_sessions)
                if choices != self._session_choices:
                    self._e_session_box.clear()
                    for sid, label in choices:
                        self._e_session_box.addItem(label, sid)
                    self._session_choices = choices
                idx = self._e_session_box.findData(s.session_id)
                if idx >= 0 and idx != self._e_session_box.currentIndex():
                    self._e_session_box.setCurrentIndex(idx)
                self._e_session_box.setVisible(len(s.available_sessions) > 1)
            finally:
                self._updating_session_box = False

    def _on_session_selected(self, idx: int) -> None:
        if self._updating_session_box or idx < 0 or self._e_session_box is None:
            return
        sid = self._e_session_box.itemData(idx)
        if sid and sid != self._selected_session_id:
            self._selected_session_id = str(sid)
            if self._ps_proc is not None and self._ps_proc.stdin:
                self._send_ps_cmd({"cmd": "select", "sid": str(sid)})
            elif self._loop is not None:
                asyncio.run_coroutine_threadsafe(self._emit_snapshot(), self._loop)

    def _begin_seek(self) -> None:
        self._seeking = True
        self._progress_animation.stop()

    def _preview_seek(self, value: int) -> None:
        if self._seeking:
            self._e_pos_lbl.setText(_format_duration(self._snapshot.duration_sec * value / 1000.0))

    def _on_seek_released(self) -> None:
        self._seeking = False
        if not self._e_seek or self._snapshot.duration_sec <= 0:
            return
        ratio = self._e_seek.value() / 1000.0
        target_sec = ratio * self._snapshot.duration_sec
        self._snapshot.position_sec = target_sec
        self._snapshot.updated_mono = time.monotonic()
        self._dispatch_control("seek", target_sec)

    def _send_ps_cmd(self, payload: dict[str, Any]) -> None:
        if self._ps_proc is not None and self._ps_proc.stdin:
            try:
                self._ps_proc.stdin.write(json.dumps(payload) + "\n")
                self._ps_proc.stdin.flush()
            except Exception:
                pass

    def _dispatch_control(self, action: str, arg: Any = None) -> None:
        if self._ps_proc is not None and self._smtc_available:
            self._send_ps_cmd({"cmd": action, "arg": arg})
            return
        if not self._smtc_available or self._loop is None:
            self._send_media_vk(action)
            return
        asyncio.run_coroutine_threadsafe(self._exec_control(action, arg), self._loop)

    @staticmethod
    def _send_media_vk(action: str) -> None:
        import ctypes

        vk_map = {"play_pause": 0xB3, "next": 0xB0, "prev": 0xB1}
        vk = vk_map.get(action)
        if not vk:
            return
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.keybd_event(vk, 0, 0, 0)
        user32.keybd_event(vk, 0, 2, 0)

    async def _exec_control(self, action: str, arg: Any) -> None:
        import importlib

        media_mod = importlib.import_module(f"{self._winrt_pkg or 'winrt'}.windows.media")
        ARM = media_mod.MediaPlaybackAutoRepeatMode

        sid = self._selected_session_id
        session = self._sessions_by_id.get(sid) if sid else None
        if session is None:
            return

        try:
            if action == "play_pause":
                await session.try_toggle_play_pause_async()
            elif action == "next":
                await session.try_skip_next_async()
            elif action == "prev":
                await session.try_skip_previous_async()
            elif action == "seek" and arg is not None:
                ticks = int(float(arg) * 10_000_000)
                await session.try_change_playback_position_async(ticks)
            elif action == "shuffle":
                await session.try_change_shuffle_active_async(not self._snapshot.shuffle)
            elif action == "repeat":
                nxt = {
                    "NONE": ARM.LIST,
                    "LIST": ARM.TRACK,
                    "TRACK": ARM.NONE,
                }.get(self._snapshot.repeat_mode, ARM.LIST)
                await session.try_change_auto_repeat_mode_async(nxt)
        except Exception:
            log.debug("Media action '%s' failed", action, exc_info=True)

    def _on_media_action(self, _event: str, payload: Any) -> None:
        if isinstance(payload, str):
            self._dispatch_control(payload)
        elif isinstance(payload, dict):
            self._dispatch_control(str(payload.get("action", "")), payload.get("arg"))

    def _on_island_state(self, _event: str, state: Any) -> None:
        self._island_state = str(state)
        self._island_visible = not self._paused and (
            self._island_state == "compact"
            or (self._island_state == "expanded" and self._media_page_visible)
        )
        self._update_tick_timer()

    def _on_island_paused(self, _event: str, paused: Any) -> None:
        self._paused = bool(paused)
        self._island_visible = not self._paused and (
            self._island_state == "compact"
            or (self._island_state == "expanded" and self._media_page_visible)
        )
        self._update_tick_timer()
        if self._ps_proc is not None:
            self._send_ps_cmd({"cmd": "pause" if paused else "resume"})
