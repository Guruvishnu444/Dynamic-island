"""System info module: battery + charging HUD, CPU, RAM, disk, network speed, optional LHM temps."""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from typing import Any, Optional
import urllib.request

import psutil
from PySide6.QtCore import QEasingCurve, QPropertyAnimation, Qt, QTimer, QObject, Signal, Slot
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QVBoxLayout,
    QWidget,
)

from edge_island.core.activity_manager import Activity
from edge_island.core.logger import get_logger
from edge_island.core.module_base import IslandModule, ModuleContext
from edge_island.core.theme import THEME_COLORS
from edge_island.core.winutil import system_reduced_motion
from edge_island.modules.media_art import ease_bar_value
from edge_island.ui.widgets.icons import make_pixmap
from edge_island.ui.widgets.gauge import RingGauge

log = get_logger("modules.system_stats")


class _TemperatureSignals(QObject):
    ready = Signal(str)

    def __init__(self, module: "SystemStatsModule") -> None:
        super().__init__()
        self._module = module
        self.ready.connect(self._deliver)

    @Slot(str)
    def _deliver(self, value: str) -> None:
        self._module._on_temperature_ready(value)


def _fmt_bytes_rate(bps: float) -> str:
    if bps < 1024:
        return f"{bps:.0f} B/s"
    if bps < 1024 * 1024:
        return f"{bps / 1024:.1f} KB/s"
    return f"{bps / (1024 * 1024):.1f} MB/s"


def _fmt_eta(secs: int) -> str:
    if secs <= 0 or secs == psutil.POWER_TIME_UNLIMITED:
        return ""
    h, rem = divmod(secs // 60, 60)
    return f"{h}h {rem}m" if h > 0 else f"{rem}m"


class _Sparkline(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(62, 18)
        self._values: deque[float] = deque(maxlen=60)
        self._color = QColor()

    def set_samples(self, values: list[float], color: str) -> None:
        self._values = deque(values[-60:], maxlen=60)
        self._color = QColor(color)
        self.update()

    def paintEvent(self, _event: Any) -> None:
        if len(self._values) < 2 or self._color.alpha() == 0:
            return
        width = max(1, self.width() - 2)
        height = max(1, self.height() - 2)
        points = [
            (1 + i * width / (len(self._values) - 1), 1 + height * (1.0 - max(0.0, min(100.0, value)) / 100.0))
            for i, value in enumerate(self._values)
        ]
        line = QPainterPath()
        line.moveTo(*points[0])
        for point in points[1:]:
            line.lineTo(*point)
        area = QPainterPath(line)
        area.lineTo(points[-1][0], self.height() - 1)
        area.lineTo(points[0][0], self.height() - 1)
        area.closeSubpath()

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        fill = QColor(self._color)
        fill.setAlphaF(0.15)
        painter.fillPath(area, fill)
        painter.setPen(QPen(self._color, 1.0))
        painter.drawPath(line)


class SystemStatsModule(IslandModule):
    id = "system_stats"
    name = "System Info"
    description = "Battery, CPU, RAM, disk, network speed, and optional LibreHardwareMonitor temps."
    priority = 40
    default_enabled = True

    def __init__(self) -> None:
        super().__init__()
        self._poll_timer = QTimer()
        self._poll_timer.setInterval(1000)
        self._poll_timer.timeout.connect(self._poll)
        self._anim_timer = QTimer()
        self._anim_timer.setInterval(33)
        self._anim_timer.timeout.connect(self._animate_bars)

        self._battery_timer = QTimer()
        self._battery_timer.setInterval(8000)
        self._battery_timer.timeout.connect(self._check_battery_transition)
        self._temperature_timer = QTimer()
        self._temperature_timer.setInterval(10000)
        self._temperature_timer.timeout.connect(self._request_temperature)
        self._temperature_signals = _TemperatureSignals(self)
        self._temperature_pending = False
        self._stopped = False

        self._last_net = psutil.net_io_counters()
        self._last_net_ts = time.monotonic()
        self._last_plugged: Optional[bool] = None
        self._low_battery_notified: bool = False
        self._island_state = "idle"
        self._paused = False
        self._page_visible = False

        self._expanded: Optional[QWidget] = None
        self._cpu_bar: Optional[QProgressBar] = None
        self._cpu_val: Optional[QLabel] = None
        self._cpu_spark: Optional[_Sparkline] = None
        self._ram_bar: Optional[QProgressBar] = None
        self._ram_val: Optional[QLabel] = None
        self._ram_spark: Optional[_Sparkline] = None
        self._disk_bar: Optional[QProgressBar] = None
        self._disk_val: Optional[QLabel] = None
        self._disk_spark: Optional[_Sparkline] = None
        self._bat_lbl: Optional[QLabel] = None
        self._bat_icon: Optional[QLabel] = None
        self._net_down_lbl: Optional[QLabel] = None
        self._net_up_lbl: Optional[QLabel] = None
        self._temp_lbl: Optional[QLabel] = None
        self._targets = {"cpu": 0.0, "ram": 0.0, "disk": 0.0}
        self._display = dict(self._targets)
        self._histories = {name: deque(maxlen=60) for name in self._targets}
        self._last_anim_mono = time.monotonic()
        self._last_high = {name: False for name in self._targets}
        self._bar_effects: dict[str, QGraphicsOpacityEffect] = {}
        self._bar_pulses: dict[str, QPropertyAnimation] = {}
        self._charging = False
        self._charge_animation: QPropertyAnimation | None = None
        self._charge_effect: QGraphicsOpacityEffect | None = None

    def start(self, ctx: ModuleContext) -> None:
        self.ctx = ctx
        self._stopped = False
        psutil.cpu_percent(interval=None)
        bat = psutil.sensors_battery()
        if bat is not None:
            self._last_plugged = bool(bat.power_plugged)

        self._poll_timer.setInterval(1000)

        ctx.event_bus.subscribe("island_state_changed", self._on_state_changed)
        ctx.event_bus.subscribe("island_paused", self._on_paused)
        ctx.event_bus.subscribe("current_page_changed", self._on_page_changed)
        self._battery_timer.start()

    def stop(self) -> None:
        self._poll_timer.stop()
        self._anim_timer.stop()
        self._battery_timer.stop()
        self._temperature_timer.stop()
        self._stopped = True
        if self._charge_animation:
            self._charge_animation.stop()
        if self.ctx:
            self.ctx.event_bus.unsubscribe("island_state_changed", self._on_state_changed)
            self.ctx.event_bus.unsubscribe("island_paused", self._on_paused)
            self.ctx.event_bus.unsubscribe("current_page_changed", self._on_page_changed)
            self.ctx.activity_manager.clear_source(self.id)

    def is_active(self) -> bool:
        return True

    def expanded_view(self) -> Optional[QWidget]:
        if self._expanded is None:
            w = QWidget()
            root = QVBoxLayout(w)
            root.setContentsMargins(2, 2, 2, 2)
            root.setSpacing(6)

            grid = QGridLayout()
            grid.setSpacing(2)

            self._cpu_bar, self._cpu_spark, self._cpu_val = self._add_metric_row(grid, 0, "CPU")
            self._ram_bar, self._ram_spark, self._ram_val = self._add_metric_row(grid, 1, "RAM")
            self._disk_bar, self._disk_spark, self._disk_val = self._add_metric_row(grid, 2, "Disk")
            root.addLayout(grid, 1)

            info_row = QHBoxLayout()
            self._bat_lbl = QLabel("Battery: --")
            self._bat_icon = QLabel()
            self._bat_icon.setFixedSize(16, 16)
            self._net_down_lbl = QLabel("↓ 0 B/s")
            self._net_up_lbl = QLabel("↑ 0 B/s")
            for label in (self._net_down_lbl, self._net_up_lbl):
                label.setFixedWidth(88)
                label.setProperty("muted", True)
                label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                font = label.font()
                font.setFamilies(["Consolas", "Cascadia Mono", "Segoe UI"])
                font.setFixedPitch(True)
                label.setFont(font)
            info_row.addWidget(self._bat_icon)
            info_row.addWidget(self._bat_lbl, 1)
            info_row.addWidget(self._net_down_lbl)
            info_row.addWidget(self._net_up_lbl)
            root.addLayout(info_row)

            self._charge_effect = QGraphicsOpacityEffect(self._bat_icon)
            self._bat_icon.setGraphicsEffect(self._charge_effect)
            self._charge_animation = QPropertyAnimation(self._charge_effect, b"opacity", self._bat_icon)
            self._charge_animation.setDuration(1800)
            self._charge_animation.setStartValue(0.78)
            self._charge_animation.setEndValue(1.0)
            self._charge_animation.setEasingCurve(QEasingCurve.Type.InOutSine)
            self._charge_animation.setLoopCount(-1)

            self._temp_lbl = QLabel("")
            self._temp_lbl.setProperty("muted", True)
            self._temp_lbl.hide()
            root.addWidget(self._temp_lbl)

            self._expanded = w
            self._apply_sparkline_visibility()
        return self._expanded

    def _add_metric_row(
        self, grid: QGridLayout, column: int, label: str
    ) -> tuple[QProgressBar, _Sparkline, QLabel]:
        bar = RingGauge(self, label)
        spark = _Sparkline()
        spark.hide()
        val_lbl = QLabel("—")
        val_lbl.setProperty("muted", True)
        val_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        grid.setColumnStretch(column, 1)
        grid.addWidget(bar, 0, column)
        grid.addWidget(spark, 1, column, Qt.AlignmentFlag.AlignCenter)
        grid.addWidget(val_lbl, 2, column)
        return bar, spark, val_lbl

    def on_event(self, event: str, _data: Any) -> None:
        if event == "config_reloaded":
            self._poll_timer.setInterval(1000)
            self._apply_sparkline_visibility()
            self._sync_timers()

    def _on_state_changed(self, _event: str, state: Any) -> None:
        self._island_state = str(state)
        self._sync_timers()
        if self._island_state == "expanded" and self._page_visible and self._expanded is not None:
            self._poll()

    def _on_page_changed(self, _event: str, page_id: Any) -> None:
        self._page_visible = str(page_id) == self.id
        self._sync_timers()
        if self._page_visible and self._island_state == "expanded":
            self._poll()

    def _on_paused(self, _event: str, paused: Any) -> None:
        self._paused = bool(paused)
        self._sync_timers()

    def _sync_timers(self) -> None:
        if self._paused or self._island_state == "hidden":
            self._poll_timer.stop()
            self._anim_timer.stop()
            self._battery_timer.stop()
            self._temperature_timer.stop()
            if self._charge_animation:
                self._charge_animation.stop()
            return
        if not self._battery_timer.isActive():
            self._battery_timer.start()
        if self._island_state == "expanded" and self._page_visible:
            if not self._poll_timer.isActive():
                self._poll_timer.start()
            if not self._animations_enabled() or self._display == self._targets:
                self._anim_timer.stop()
            elif not self._anim_timer.isActive():
                self._last_anim_mono = time.monotonic()
                self._anim_timer.start()
            if self._charging and self._animations_enabled() and self._charge_animation:
                if self._charge_animation.state() != QPropertyAnimation.State.Running:
                    self._charge_animation.start()
            if self.settings().get("show_temperature", True):
                if not self._temperature_timer.isActive():
                    self._temperature_timer.start()
                self._request_temperature()
            else:
                self._temperature_timer.stop()
        else:
            self._poll_timer.stop()
            self._anim_timer.stop()
            self._temperature_timer.stop()
            if self._charge_animation:
                self._charge_animation.stop()

    def _check_battery_transition(self) -> None:
        bat = psutil.sensors_battery()
        if bat is None:
            return
        plugged = bool(bat.power_plugged)
        if self._last_plugged is not None and plugged != self._last_plugged and self.ctx:
            dur = int(self.ctx.config.get("activities", "charging_duration_ms", default=2500))
            state_txt = "Charging" if plugged else "On Battery"
            self.ctx.activity_manager.push(
                Activity(
                    id="power_state",
                    source=self.id,
                    priority=78,
                    title=f"Power · {state_txt} ({bat.percent:.0f}%)",
                    duration_ms=dur,
                )
            )
        if not plugged and bat.percent <= 20:
            if not self._low_battery_notified and self.ctx:
                self._low_battery_notified = True
                self.ctx.activity_manager.push(
                    Activity(
                        id="low_battery",
                        source=self.id,
                        priority=90,
                        title=f"Low Battery ({bat.percent:.0f}%)",
                        duration_ms=4500,
                    )
                )
        elif plugged or bat.percent >= 25:
            self._low_battery_notified = False
        self._last_plugged = plugged

    def _animations_enabled(self) -> bool:
        if not self.ctx:
            return False
        reduce_motion = str(self.ctx.config.get("animation", "reduce_motion", default="auto"))
        return reduce_motion != "on" and not (
            reduce_motion == "auto" and system_reduced_motion()
        )

    def _apply_sparkline_visibility(self) -> None:
        visible = bool(self.settings().get("sparklines", False))
        for spark in (self._cpu_spark, self._ram_spark, self._disk_spark):
            if spark:
                spark.setVisible(visible)

    def _animate_bars(self) -> None:
        now = time.monotonic()
        elapsed = min(0.1, max(0.0, now - self._last_anim_mono))
        self._last_anim_mono = now
        bars = {
            "cpu": self._cpu_bar,
            "ram": self._ram_bar,
            "disk": self._disk_bar,
        }
        if not self._animations_enabled():
            self._display.update(self._targets)
        else:
            for name, target in self._targets.items():
                value = ease_bar_value(self._display[name], target, elapsed, 0.3)
                self._display[name] = target if abs(value - target) < 0.2 else value
        for name, bar in bars.items():
            if bar:
                bar.setValue(int(round(self._display[name])))
        if self._display == self._targets:
            self._anim_timer.stop()

    def _apply_bar_threshold(self, key: str, bar: QProgressBar, val_lbl: QLabel, pct: float) -> None:
        if not self.ctx:
            return
        high = pct > 90.0
        val_lbl.setToolTip(f"{key.upper()} usage: {pct:.1f}%")
        if high and not self._last_high[key] and self._animations_enabled():
            effect = self._bar_effects.get(key)
            if effect is None:
                effect = QGraphicsOpacityEffect(bar)
                bar.setGraphicsEffect(effect)
                self._bar_effects[key] = effect
            pulse = self._bar_pulses.get(key)
            if pulse is None:
                pulse = QPropertyAnimation(effect, b"opacity", bar)
                pulse.setDuration(320)
                pulse.setKeyValueAt(0.0, 1.0)
                pulse.setKeyValueAt(0.45, 0.48)
                pulse.setEndValue(1.0)
                pulse.setEasingCurve(QEasingCurve.Type.InOutSine)
                self._bar_pulses[key] = pulse
            pulse.stop()
            pulse.start()
        elif not high and key in self._bar_effects:
            self._bar_effects[key].setOpacity(1.0)
        self._last_high[key] = high

    def _poll(self) -> None:
        if self._expanded is None:
            return
        cpu = psutil.cpu_percent(interval=None)
        mem = psutil.virtual_memory()
        disk = psutil.disk_usage("C:\\")
        percentages = {"cpu": cpu, "ram": mem.percent, "disk": disk.percent}
        bars = {"cpu": self._cpu_bar, "ram": self._ram_bar, "disk": self._disk_bar}
        labels = {"cpu": self._cpu_val, "ram": self._ram_val, "disk": self._disk_val}
        sparks = {"cpu": self._cpu_spark, "ram": self._ram_spark, "disk": self._disk_spark}
        accent = self.ctx.theme.page_accents(self.id)[0] if self.ctx else THEME_COLORS["accent"]

        for name, pct in percentages.items():
            self._targets[name] = max(0.0, min(100.0, float(pct)))
            self._histories[name].append(self._targets[name])
            bar = bars[name]
            label = labels[name]
            spark = sparks[name]
            if bar and label:
                self._apply_bar_threshold(name, bar, label, pct)
            if spark:
                spark.set_samples(list(self._histories[name]), accent)

        if not self._animations_enabled():
            self._display.update(self._targets)
            for name, bar in bars.items():
                if bar:
                    bar.setValue(int(round(self._targets[name])))
        elif self._display != self._targets and not self._anim_timer.isActive():
            self._last_anim_mono = time.monotonic()
            self._anim_timer.start()

        if self._cpu_val:
            threads = psutil.cpu_count()
            self._cpu_val.setText(f"{threads} threads" if threads else "Processor")
        if self._ram_val:
            used_gb = mem.used / (1024 ** 3)
            total_gb = mem.total / (1024 ** 3)
            self._ram_val.setText(f"{used_gb:.1f}/{total_gb:.0f} GB")
        if self._disk_val:
            self._disk_val.setText(f"{disk.free / (1024 ** 3):.0f} GB free")

        now = time.monotonic()
        net = psutil.net_io_counters()
        dt = max(0.1, now - self._last_net_ts)
        down_bps = max(0.0, (net.bytes_recv - self._last_net.bytes_recv) / dt)
        up_bps = max(0.0, (net.bytes_sent - self._last_net.bytes_sent) / dt)
        self._last_net = net
        self._last_net_ts = now
        if self._net_down_lbl:
            self._net_down_lbl.setText(f"{chr(0x2193)} {_fmt_bytes_rate(down_bps)}")
        if self._net_up_lbl:
            self._net_up_lbl.setText(f"{chr(0x2191)} {_fmt_bytes_rate(up_bps)}")

        bat = psutil.sensors_battery()
        if self._bat_lbl:
            if bat is None:
                self._charging = False
                self._bat_lbl.setText("AC Power (Desktop)")
                if self._bat_icon:
                    self._bat_icon.clear()
                self._bat_lbl.setStyleSheet("")
            else:
                self._charging = bool(bat.power_plugged)
                mode = "Charging" if self._charging else "Battery"
                eta = _fmt_eta(bat.secsleft)
                eta_suffix = f" {chr(0x00B7)} {eta}" if eta and not self._charging else ""
                self._bat_lbl.setText(f"{mode} {chr(0x00B7)} {bat.percent:.0f}%{eta_suffix}")
                if self._bat_icon:
                    color = accent
                    self._bat_icon.setPixmap(make_pixmap("bolt", color, 14) if self._charging else QPixmap())
                if bat.percent < 15.0 and self.ctx and not self._charging:
                    alert = self.ctx.theme.color("danger").name()
                    self._bat_lbl.setStyleSheet(f"color: {alert};")
                else:
                    self._bat_lbl.setStyleSheet("")
            if self._charge_animation:
                should_charge_animate = self._charging and self._island_state == "expanded" and self._animations_enabled()
                if should_charge_animate and self._charge_animation.state() != QPropertyAnimation.State.Running:
                    self._charge_animation.start()
                elif not should_charge_animate:
                    self._charge_animation.stop()
                    if self._charge_effect:
                        self._charge_effect.setOpacity(1.0)

    def _request_temperature(self) -> None:
        if self._temperature_pending or self._stopped or not self.settings().get("show_temperature", True):
            return
        self._temperature_pending = True
        threading.Thread(target=self._temperature_worker, daemon=True, name="EdgeIslandTempProbe").start()

    def _temperature_worker(self) -> None:
        self._temperature_signals.ready.emit(self._read_lhm_temp())

    def _on_temperature_ready(self, value: str) -> None:
        self._temperature_pending = False
        if self._stopped or self._temp_lbl is None:
            return
        if value:
            self._temp_lbl.setText(value)
            self._temp_lbl.show()
        else:
            self._temp_lbl.hide()

    @staticmethod
    def _read_lhm_temp() -> str:
        """Read CPU/GPU temp only if LibreHardwareMonitor is running locally."""
        try:
            lhm_running = any(
                (p.info["name"] or "").lower().startswith("librehardwaremonitor")
                for p in psutil.process_iter(["name"])
            )
            if not lhm_running:
                return ""
            with urllib.request.urlopen("http://127.0.0.1:8085/data.json", timeout=0.5) as resp:
                raw = resp.read(2_000_001)
            if len(raw) > 2_000_000:
                return ""
            data = json.loads(raw.decode("utf-8"))
            temps: list[str] = []

            def _walk(node: dict) -> None:
                if not isinstance(node, dict):
                    return
                if "Value" in node and "Text" in node and "°C" in str(node.get("Value", "")):
                    if len(temps) < 3:
                        temps.append(f"{node['Text']}: {node['Value']}")
                for ch in node.get("Children", ()):
                    _walk(ch)

            _walk(data)
            return "  |  ".join(temps)
        except Exception:
            log.debug("Local hardware monitor temperature lookup failed", exc_info=True)
            return ""
