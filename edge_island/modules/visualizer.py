"""WASAPI loopback FFT audio visualizer (off by default, auto-pauses when idle)."""

from __future__ import annotations

import threading
from typing import Any, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPaintEvent, QPalette
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from edge_island.core.logger import get_logger
from edge_island.core.module_base import IslandModule, ModuleContext

log = get_logger("modules.visualizer")


class _BarsCanvas(QWidget):
    """Lightweight painted FFT bars widget."""

    def __init__(self, bar_count: int = 16, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._levels: list[float] = [0.08] * bar_count
        self._color = self.palette().color(QPalette.ColorRole.Highlight)
        self.setMinimumHeight(24)

    def set_color(self, color: QColor) -> None:
        self._color = color
        self.update()

    def set_levels(self, levels: list[float]) -> None:
        self._levels = levels
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        n = max(1, len(self._levels))
        w = self.width()
        h = self.height()
        gap = 3.0
        bar_w = max(2.0, (w - gap * (n - 1)) / n)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self._color)
        for i, val in enumerate(self._levels):
            bh = max(3.0, min(float(h), val * float(h)))
            x = i * (bar_w + gap)
            y = (h - bh) / 2.0
            p.drawRoundedRect(x, y, bar_w, bh, bar_w / 2.0, bar_w / 2.0)


class VisualizerModule(IslandModule):
    id = "visualizer"
    name = "Audio Visualizer"
    description = "WASAPI loopback FFT bars (off by default, auto-pauses when silent)."
    priority = 32
    default_enabled = False

    def __init__(self) -> None:
        super().__init__()
        self._render_timer = QTimer()
        self._render_timer.timeout.connect(self._tick_render)

        self._bar_count: int = 16
        self._levels: list[float] = [0.05] * 16
        self._latest_bins: list[float] = [0.05] * 16
        self._lock = threading.Lock()
        self._stop_flag = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._is_playing: bool = False
        self._visible: bool = True
        self._disabled_reason: str = ""

        self._compact_canvas: Optional[_BarsCanvas] = None
        self._expanded: Optional[QWidget] = None
        self._exp_canvas: Optional[_BarsCanvas] = None
        self._status_lbl: Optional[QLabel] = None

    def status_reason(self) -> str:
        if self._disabled_reason:
            return self._disabled_reason
        return "Active" if (self._is_playing and self._visible) else "Paused (idle/silent)"

    def start(self, ctx: ModuleContext) -> None:
        self.ctx = ctx
        self._bar_count = max(8, min(32, int(self.settings().get("bar_count", 16))))
        fps = max(10, min(30, int(self.settings().get("fps", 24))))
        self._render_timer.setInterval(int(1000 / fps))
        self._levels = [0.05] * self._bar_count
        self._latest_bins = [0.05] * self._bar_count

        ctx.event_bus.subscribe("media_updated", self._on_media_updated)
        ctx.event_bus.subscribe("island_state_changed", self._on_state_changed)
        ctx.event_bus.subscribe("island_paused", self._on_paused)
        ctx.event_bus.subscribe("theme_reloaded", self._on_theme_reloaded)
        self._on_theme_reloaded("theme_reloaded", ctx.theme.data)

    def stop(self) -> None:
        self._stop_capture()
        self._render_timer.stop()
        if self.ctx:
            self.ctx.event_bus.unsubscribe("media_updated", self._on_media_updated)
            self.ctx.event_bus.unsubscribe("island_state_changed", self._on_state_changed)
            self.ctx.event_bus.unsubscribe("island_paused", self._on_paused)
            self.ctx.event_bus.unsubscribe("theme_reloaded", self._on_theme_reloaded)

    def compact_view(self) -> Optional[QWidget]:
        if self._compact_canvas is None:
            self._compact_canvas = _BarsCanvas(self._bar_count)
            self._compact_canvas.setFixedHeight(22)
            if self.ctx:
                self._compact_canvas.set_color(self.ctx.theme.color("accent"))
        return self._compact_canvas

    def expanded_view(self) -> Optional[QWidget]:
        if self._expanded is None:
            w = QWidget()
            lay = QVBoxLayout(w)
            lay.setContentsMargins(4, 4, 4, 4)
            lay.setSpacing(8)

            top = QHBoxLayout()
            self._status_lbl = QLabel("WASAPI Loopback · Auto-paused when silent")
            self._status_lbl.setProperty("muted", True)
            toggle_btn = QPushButton("Force Test")
            toggle_btn.setFixedHeight(22)
            toggle_btn.setCheckable(True)
            toggle_btn.toggled.connect(self._on_force_toggled)
            top.addWidget(self._status_lbl, 1)
            top.addWidget(toggle_btn)
            lay.addLayout(top)

            self._exp_canvas = _BarsCanvas(self._bar_count)
            self._exp_canvas.setMinimumHeight(90)
            if self.ctx:
                self._exp_canvas.set_color(self.ctx.theme.color("accent"))
            lay.addWidget(self._exp_canvas, 1)
            self._expanded = w
        return self._expanded

    def _on_force_toggled(self, checked: bool) -> None:
        self._is_playing = checked
        self._sync_capture()

    def _on_media_updated(self, _event: str, snap: Any) -> None:
        self._is_playing = bool(getattr(snap, "is_playing", False))
        self._sync_capture()

    def _on_state_changed(self, _event: str, state: Any) -> None:
        self._visible = state != "hidden"
        self._sync_capture()

    def _on_paused(self, _event: str, paused: Any) -> None:
        self._visible = not bool(paused)
        self._sync_capture()

    def _on_theme_reloaded(self, _event: str, _data: Any) -> None:
        color = self.ctx.theme.color("accent") if self.ctx else QColor()
        if self._compact_canvas:
            self._compact_canvas.set_color(color)
        if self._exp_canvas:
            self._exp_canvas.set_color(color)

    def _sync_capture(self) -> None:
        if self._disabled_reason:
            self._stop_capture()
            self._render_timer.stop()
            if self._status_lbl:
                self._status_lbl.setText(self._disabled_reason)
            return
        active = self._is_playing and self._visible
        if active:
            self._start_capture()
            if not self._render_timer.isActive():
                self._render_timer.start()
            if self._status_lbl:
                self._status_lbl.setText("WASAPI Loopback · Active")
        else:
            self._stop_capture()
            self._render_timer.stop()
            if self._status_lbl:
                self._status_lbl.setText("WASAPI Loopback · Paused (no active playback)")

    def _start_capture(self) -> None:
        if self._disabled_reason or (self._thread is not None and self._thread.is_alive()):
            return
        self._stop_flag.clear()
        self._thread = threading.Thread(
            target=self._capture_loop, name="EdgeIsland-WASAPI", daemon=True
        )
        self._thread.start()

    def _stop_capture(self) -> None:
        self._stop_flag.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None

    def _capture_loop(self) -> None:
        try:
            import numpy as np
            import pyaudiowpatch as pyaudio
        except Exception as exc:
            self._disabled_reason = f"Disabled: audio loopback unavailable ({exc})"
            log.info("Visualizer disabled: %s", exc)
            return

        p = pyaudio.PyAudio()
        stream = None
        try:
            loopback = p.get_default_wasapi_loopback()
            rate = int(loopback["defaultSampleRate"])
            channels = int(loopback["maxInputChannels"])
            chunk = 1024
            stream = p.open(
                format=pyaudio.paInt16,
                channels=channels,
                rate=rate,
                frames_per_buffer=chunk,
                input=True,
                input_device_index=loopback["index"],
            )
            window = np.hanning(chunk)
            while not self._stop_flag.is_set():
                raw = stream.read(chunk, exception_on_overflow=False)
                samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
                if channels > 1:
                    samples = samples.reshape(-1, channels).mean(axis=1)
                if len(samples) != chunk:
                    continue
                spectrum = np.abs(np.fft.rfft(samples * window))
                # Group FFT bins logarithmically across bar_count
                bins = np.array_split(spectrum[2 : len(spectrum) // 2], self._bar_count)
                vals = [
                    min(1.0, float(np.mean(b) / 90000.0) ** 0.7) if len(b) else 0.05
                    for b in bins
                ]
                with self._lock:
                    self._latest_bins = vals
        except Exception as exc:
            self._disabled_reason = f"Disabled: no WASAPI loopback device ({exc})"
            log.info("Visualizer WASAPI loopback unavailable: %s", exc)
        finally:
            if stream is not None:
                try:
                    stream.stop_stream()
                    stream.close()
                except Exception:
                    pass
            p.terminate()

    def _tick_render(self) -> None:
        with self._lock:
            target = list(self._latest_bins)
        for i in range(len(self._levels)):
            # Smooth attack / decay
            cur = self._levels[i]
            nxt = target[i] if i < len(target) else 0.05
            self._levels[i] = cur * 0.55 + nxt * 0.45

        if self._compact_canvas and self._compact_canvas.isVisible():
            self._compact_canvas.set_levels(self._levels)
        if self._exp_canvas and self._exp_canvas.isVisible():
            self._exp_canvas.set_levels(self._levels)
        if self.ctx and self._is_playing and self._visible:
            self.ctx.event_bus.emit("visualizer_levels", self._levels[:5])
