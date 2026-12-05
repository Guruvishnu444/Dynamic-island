"""Timer, Stopwatch, and Pomodoro live activity module with quick presets."""

from __future__ import annotations

from typing import Optional
import winsound

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from edge_island.core.activity_manager import Activity
from edge_island.core.module_base import IslandModule, ModuleContext


def _fmt_mmss(total_sec: int) -> str:
    total_sec = max(0, int(total_sec))
    h, rem = divmod(total_sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


class TimerModule(IslandModule):
    id = "timer"
    name = "Timer & Pomodoro"
    description = "Countdown presets, stopwatch, and Pomodoro cycles as live activities."
    priority = 75
    default_enabled = True

    def __init__(self) -> None:
        super().__init__()
        self._timer = QTimer()
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._on_tick)

        self._mode: str = "timer"  # timer | stopwatch | pomodoro
        self._running: bool = False
        self._seconds: int = 300
        self._pomo_phase: str = "Work"

        self._compact: Optional[QWidget] = None
        self._c_lbl: Optional[QLabel] = None

        self._expanded: Optional[QWidget] = None
        self._e_display: Optional[QLabel] = None
        self._e_status: Optional[QLabel] = None
        self._e_start_btn: Optional[QPushButton] = None
        self._e_custom_spin: Optional[QSpinBox] = None

    def start(self, ctx: ModuleContext) -> None:
        self.ctx = ctx

    def stop(self) -> None:
        self._timer.stop()
        self._running = False
        if self.ctx:
            self.ctx.activity_manager.clear_source(self.id)

    def compact_view(self) -> Optional[QWidget]:
        if self._compact is None:
            w = QWidget()
            lay = QHBoxLayout(w)
            lay.setContentsMargins(4, 0, 4, 0)
            self._c_lbl = QLabel("Timer · 05:00")
            self._c_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lay.addWidget(self._c_lbl)
            self._compact = w
        self._sync_labels()
        return self._compact

    def expanded_view(self) -> Optional[QWidget]:
        if self._expanded is None:
            w = QWidget()
            root = QVBoxLayout(w)
            root.setContentsMargins(2, 2, 2, 2)
            root.setSpacing(6)

            mode_row = QHBoxLayout()
            for m_id, label in (("timer", "Timer"), ("stopwatch", "Stopwatch"), ("pomodoro", "Pomodoro")):
                b = QPushButton(label)
                b.setFixedHeight(24)
                b.clicked.connect(lambda _=False, md=m_id: self._set_mode(md))
                mode_row.addWidget(b)
            root.addLayout(mode_row)

            self._e_display = QLabel("05:00")
            f = QFont()
            f.setPointSize(22)
            f.setBold(True)
            self._e_display.setFont(f)
            self._e_display.setAlignment(Qt.AlignmentFlag.AlignCenter)

            self._e_status = QLabel("Ready")
            self._e_status.setProperty("muted", True)
            self._e_status.setAlignment(Qt.AlignmentFlag.AlignCenter)

            root.addWidget(self._e_display)
            root.addWidget(self._e_status)

            # Presets row
            presets = QHBoxLayout()
            for mins in self.settings().get("presets_minutes", [1, 5, 15, 25]):
                pb = QPushButton(f"{mins}m")
                pb.setFixedHeight(24)
                pb.clicked.connect(lambda _=False, m=int(mins): self._start_preset(m))
                presets.addWidget(pb)

            self._e_custom_spin = QSpinBox()
            self._e_custom_spin.setRange(1, 240)
            self._e_custom_spin.setValue(10)
            self._e_custom_spin.setSuffix("m")
            set_b = QPushButton("Set")
            set_b.setFixedHeight(24)
            set_b.clicked.connect(lambda: self._start_preset(self._e_custom_spin.value()))
            presets.addWidget(self._e_custom_spin)
            presets.addWidget(set_b)
            root.addLayout(presets)

            # Action row
            act_row = QHBoxLayout()
            self._e_start_btn = QPushButton("Start")
            self._e_start_btn.clicked.connect(self._toggle_run)
            reset_btn = QPushButton("Reset")
            reset_btn.clicked.connect(self._reset)
            act_row.addStretch(1)
            act_row.addWidget(self._e_start_btn)
            act_row.addWidget(reset_btn)
            act_row.addStretch(1)
            root.addLayout(act_row)

            self._expanded = w
        self._sync_labels()
        return self._expanded

    def _set_mode(self, mode: str) -> None:
        self._timer.stop()
        self._running = False
        self._mode = mode
        if mode == "stopwatch":
            self._seconds = 0
        elif mode == "pomodoro":
            self._pomo_phase = "Work"
            self._seconds = int(self.settings().get("pomodoro_work_min", 25)) * 60
        else:
            self._seconds = 300
        if self.ctx:
            self.ctx.activity_manager.remove("timer_live")
        self._sync_labels()

    def _start_preset(self, minutes: int) -> None:
        self._mode = "timer"
        self._seconds = max(1, minutes) * 60
        self._running = True
        self._timer.start()
        self._push_activity()
        self._sync_labels()

    def _toggle_run(self) -> None:
        if self._running:
            self._running = False
            self._timer.stop()
        else:
            if self._mode != "stopwatch" and self._seconds <= 0:
                self._seconds = 300
            self._running = True
            self._timer.start()
            self._push_activity()
        self._sync_labels()

    def _reset(self) -> None:
        self._timer.stop()
        self._running = False
        if self._mode == "stopwatch":
            self._seconds = 0
        elif self._mode == "pomodoro":
            self._pomo_phase = "Work"
            self._seconds = int(self.settings().get("pomodoro_work_min", 25)) * 60
        else:
            self._seconds = 300
        if self.ctx:
            self.ctx.activity_manager.remove("timer_live")
        self._sync_labels()

    def _on_tick(self) -> None:
        if self._mode == "stopwatch":
            self._seconds += 1
        else:
            self._seconds -= 1
            if self._seconds <= 0:
                self._seconds = 0
                self._handle_finished()
        self._sync_labels()
        if self._running:
            self._push_activity()

    def _handle_finished(self) -> None:
        try:
            winsound.MessageBeep(winsound.MB_ICONASTERISK)
        except Exception:
            pass

        if self._mode == "pomodoro":
            if self._pomo_phase == "Work":
                self._pomo_phase = "Break"
                self._seconds = int(self.settings().get("pomodoro_break_min", 5)) * 60
            else:
                self._pomo_phase = "Work"
                self._seconds = int(self.settings().get("pomodoro_work_min", 25)) * 60
            return

        self._running = False
        self._timer.stop()
        if self.ctx:
            self.ctx.activity_manager.push(
                Activity(
                    id="timer_live",
                    source=self.id,
                    priority=82,
                    title="Timer Complete",
                    duration_ms=4000,
                )
            )

    def _push_activity(self) -> None:
        if not self.ctx:
            return
        self.ctx.activity_manager.push(
            Activity(
                id="timer_live",
                source=self.id,
                priority=self.priority,
                title=self._status_prefix(),
                compact_widget=self.compact_view(),
                duration_ms=0,
            )
        )

    def _status_prefix(self) -> str:
        t = _fmt_mmss(self._seconds)
        if self._mode == "stopwatch":
            return f"Stopwatch · {t}"
        if self._mode == "pomodoro":
            return f"{self._pomo_phase} · {t}"
        return f"Timer · {t}"

    def _sync_labels(self) -> None:
        txt = self._status_prefix()
        if self._c_lbl:
            self._c_lbl.setText(txt)
        if self._e_display:
            self._e_display.setText(_fmt_mmss(self._seconds))
        if self._e_status:
            state = "Running" if self._running else "Paused"
            extra = f" · {self._pomo_phase}" if self._mode == "pomodoro" else ""
            self._e_status.setText(f"{self._mode.capitalize()}{extra} ({state})")
        if self._e_start_btn:
            self._e_start_btn.setText("Pause" if self._running else "Start")
