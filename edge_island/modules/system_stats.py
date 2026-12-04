"""System info module: battery + charging HUD, CPU, RAM, disk, network speed, optional LHM temps."""

from __future__ import annotations

import json
import time
from typing import Any, Optional
import urllib.request

import psutil
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QProgressBar, QVBoxLayout, QWidget

from edge_island.core.activity_manager import Activity
from edge_island.core.logger import get_logger
from edge_island.core.module_base import IslandModule, ModuleContext

log = get_logger("modules.system_stats")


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


class SystemStatsModule(IslandModule):
    id = "system_stats"
    name = "System Info"
    description = "Battery, CPU, RAM, disk, network speed, and optional LibreHardwareMonitor temps."
    priority = 40
    default_enabled = True

    def __init__(self) -> None:
        super().__init__()
        self._poll_timer = QTimer()
        self._poll_timer.timeout.connect(self._poll)

        self._battery_timer = QTimer()
        self._battery_timer.setInterval(8000)
        self._battery_timer.timeout.connect(self._check_battery_transition)

        self._last_net = psutil.net_io_counters()
        self._last_net_ts = time.monotonic()
        self._last_plugged: Optional[bool] = None
        self._island_state = "idle"
        self._paused = False

        self._expanded: Optional[QWidget] = None
        self._cpu_bar: Optional[QProgressBar] = None
        self._cpu_val: Optional[QLabel] = None
        self._ram_bar: Optional[QProgressBar] = None
        self._ram_val: Optional[QLabel] = None
        self._disk_bar: Optional[QProgressBar] = None
        self._disk_val: Optional[QLabel] = None
        self._bat_lbl: Optional[QLabel] = None
        self._net_lbl: Optional[QLabel] = None
        self._temp_lbl: Optional[QLabel] = None

    def start(self, ctx: ModuleContext) -> None:
        self.ctx = ctx
        psutil.cpu_percent(interval=None)
        bat = psutil.sensors_battery()
        if bat is not None:
            self._last_plugged = bool(bat.power_plugged)

        interval = int(self.settings().get("poll_interval_ms", 2000))
        self._poll_timer.setInterval(max(1000, interval))

        ctx.event_bus.subscribe("island_state_changed", self._on_state_changed)
        ctx.event_bus.subscribe("island_paused", self._on_paused)
        self._battery_timer.start()

    def stop(self) -> None:
        self._poll_timer.stop()
        self._battery_timer.stop()
        if self.ctx:
            self.ctx.event_bus.unsubscribe("island_state_changed", self._on_state_changed)
            self.ctx.event_bus.unsubscribe("island_paused", self._on_paused)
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
            grid.setSpacing(6)

            self._cpu_bar, self._cpu_val = self._add_metric_row(grid, 0, "CPU")
            self._ram_bar, self._ram_val = self._add_metric_row(grid, 1, "RAM")
            self._disk_bar, self._disk_val = self._add_metric_row(grid, 2, "Disk")
            root.addLayout(grid)

            info_row = QHBoxLayout()
            self._bat_lbl = QLabel("Battery: --")
            self._net_lbl = QLabel("Net: --")
            self._net_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            info_row.addWidget(self._bat_lbl, 1)
            info_row.addWidget(self._net_lbl, 1)
            root.addLayout(info_row)

            self._temp_lbl = QLabel("")
            self._temp_lbl.setProperty("muted", True)
            self._temp_lbl.hide()
            root.addWidget(self._temp_lbl)

            self._expanded = w
            self._poll()
        return self._expanded

    @staticmethod
    def _add_metric_row(
        grid: QGridLayout, row: int, label: str
    ) -> tuple[QProgressBar, QLabel]:
        name_lbl = QLabel(label)
        name_lbl.setFixedWidth(40)
        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setTextVisible(False)
        bar.setFixedHeight(8)
        val_lbl = QLabel("0%")
        val_lbl.setFixedWidth(96)
        val_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        grid.addWidget(name_lbl, row, 0)
        grid.addWidget(bar, row, 1)
        grid.addWidget(val_lbl, row, 2)
        return bar, val_lbl

    def on_event(self, event: str, _data: Any) -> None:
        if event == "config_reloaded":
            interval = int(self.settings().get("poll_interval_ms", 2000))
            self._poll_timer.setInterval(max(1000, interval))

    def _on_state_changed(self, _event: str, state: Any) -> None:
        self._island_state = str(state)
        self._sync_timers()
        if self._island_state == "expanded" and self._expanded is not None:
            self._poll()

    def _on_paused(self, _event: str, paused: Any) -> None:
        self._paused = bool(paused)
        self._sync_timers()

    def _sync_timers(self) -> None:
        if self._paused or self._island_state == "hidden":
            self._poll_timer.stop()
            self._battery_timer.stop()
            return
        if not self._battery_timer.isActive():
            self._battery_timer.start()
        if self._island_state == "expanded":
            if not self._poll_timer.isActive():
                self._poll_timer.start()
        else:
            self._poll_timer.stop()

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
        self._last_plugged = plugged

    def _apply_bar_threshold(self, bar: QProgressBar, pct: float) -> None:
        if not self.ctx:
            return
        t = self.ctx.theme.data
        if pct >= 90.0:
            color = str(t.get("danger", "#F87171"))
        elif pct >= 75.0:
            color = str(t.get("warning", "#FBBF24"))
        else:
            color = str(t.get("accent", "#5B8CFF"))
        bar.setStyleSheet(f"QProgressBar::chunk {{ background-color: {color}; border-radius: 4px; }}")

    def _poll(self) -> None:
        if self._expanded is None:
            return
        cpu = psutil.cpu_percent(interval=None)
        mem = psutil.virtual_memory()
        disk = psutil.disk_usage("C:\\")

        if self._cpu_bar and self._cpu_val:
            self._cpu_bar.setValue(int(round(cpu)))
            self._apply_bar_threshold(self._cpu_bar, cpu)
            self._cpu_val.setText(f"{cpu:.0f}%")

        if self._ram_bar and self._ram_val:
            self._ram_bar.setValue(int(round(mem.percent)))
            self._apply_bar_threshold(self._ram_bar, mem.percent)
            used_gb = mem.used / (1024 ** 3)
            tot_gb = mem.total / (1024 ** 3)
            self._ram_val.setText(f"{used_gb:.1f}/{tot_gb:.0f} GB")

        if self._disk_bar and self._disk_val:
            self._disk_bar.setValue(int(round(disk.percent)))
            self._apply_bar_threshold(self._disk_bar, disk.percent)
            self._disk_val.setText(f"{disk.percent:.0f}% C:")

        now = time.monotonic()
        net = psutil.net_io_counters()
        dt = max(0.1, now - self._last_net_ts)
        down_bps = (net.bytes_recv - self._last_net.bytes_recv) / dt
        up_bps = (net.bytes_sent - self._last_net.bytes_sent) / dt
        self._last_net = net
        self._last_net_ts = now
        if self._net_lbl:
            self._net_lbl.setText(f"↓ {_fmt_bytes_rate(down_bps)}  ↑ {_fmt_bytes_rate(up_bps)}")

        bat = psutil.sensors_battery()
        if self._bat_lbl:
            if bat is None:
                self._bat_lbl.setText("AC Power (Desktop)")
            else:
                mode_lbl = "Charging" if bat.power_plugged else "Battery"
                eta = _fmt_eta(bat.secsleft)
                eta_str = f" · {eta}" if eta and not bat.power_plugged else ""
                self._bat_lbl.setText(f"{mode_lbl} · {bat.percent:.0f}%{eta_str}")

        if self.settings().get("show_temperature", True) and self._temp_lbl:
            temp_txt = self._read_lhm_temp()
            if temp_txt:
                self._temp_lbl.setText(temp_txt)
                self._temp_lbl.show()
            else:
                self._temp_lbl.hide()

    @staticmethod
    def _read_lhm_temp() -> str:
        """Read CPU/GPU temp only if LibreHardwareMonitor is running locally."""
        lhm_running = any(
            (p.info["name"] or "").lower().startswith("librehardwaremonitor")
            for p in psutil.process_iter(["name"])
        )
        if not lhm_running:
            return ""
        try:
            with urllib.request.urlopen("http://127.0.0.1:8085/data.json", timeout=0.3) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            temps: list[str] = []

            def _walk(node: dict) -> None:
                if "Value" in node and "Text" in node and "°C" in str(node.get("Value", "")):
                    if len(temps) < 3:
                        temps.append(f"{node['Text']}: {node['Value']}")
                for ch in node.get("Children", ()):
                    _walk(ch)

            _walk(data)
            return "  |  ".join(temps)
        except Exception:
            return ""
