"""Template plugin for Edge Island.

Drop any `.py` file (not starting with `_`) into `edge_island/modules/` with a
subclass of `IslandModule` and a unique `id`. It will be auto-discovered on startup
or config reload.
"""

from __future__ import annotations

from typing import Any, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget

from edge_island.core.activity_manager import Activity
from edge_island.core.module_base import IslandModule, ModuleContext


class ExamplePlugin(IslandModule):
    id = "example_plugin"
    name = "Example Plugin"
    description = "Minimal template demonstrating compact & expanded views and events."
    priority = 10
    default_enabled = False
    settings_schema = {
        "greeting": {"type": "str", "default": "Hello from Example Plugin!"},
    }

    def __init__(self) -> None:
        super().__init__()
        self._compact: Optional[QWidget] = None
        self._expanded: Optional[QWidget] = None

    def start(self, ctx: ModuleContext) -> None:
        self.ctx = ctx

    def stop(self) -> None:
        if self.ctx:
            self.ctx.activity_manager.clear_source(self.id)

    def compact_view(self) -> Optional[QWidget]:
        if self._compact is None:
            self._compact = QLabel("★ Example")
            self._compact.setAlignment(Qt.AlignmentFlag.AlignCenter)
        return self._compact

    def expanded_view(self) -> Optional[QWidget]:
        if self._expanded is None:
            w = QWidget()
            lay = QVBoxLayout(w)
            greeting = self.settings().get("greeting", "Hello from Example Plugin!")
            lbl = QLabel(greeting)
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            btn = QPushButton("Trigger Compact Activity (2s)")
            btn.clicked.connect(self._trigger_activity)
            lay.addWidget(lbl)
            lay.addWidget(btn)
            self._expanded = w
        return self._expanded

    def _trigger_activity(self) -> None:
        if not self.ctx:
            return
        self.ctx.activity_manager.push(
            Activity(
                id=f"{self.id}_ping",
                source=self.id,
                priority=70,
                title="Example Plugin Ping",
                compact_widget=self.compact_view(),
                duration_ms=2000,
            )
        )

    def on_event(self, event: str, data: Any) -> None:
        return None
