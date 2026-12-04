"""Quick Apps launcher grid with drag-and-drop, icon extraction, and reordering."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
from typing import Any, Optional
from urllib.parse import urlparse

from PySide6.QtCore import QFileInfo, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import (
    QFileDialog,
    QFileIconProvider,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from edge_island.core.logger import get_logger
from edge_island.core.module_base import IslandModule, ModuleContext
from edge_island.ui.widgets.icons import make_icon

log = get_logger("modules.quick_apps")


class QuickAppsModule(IslandModule):
    id = "quick_apps"
    name = "Quick Apps"
    description = "Launch apps, folders, URLs, or scripts. Drag & drop onto the island to add."
    priority = 45
    default_enabled = True

    def __init__(self) -> None:
        super().__init__()
        self._items: list[dict[str, str]] = []
        self._icon_provider = QFileIconProvider()
        self._icon_cache: dict[str, QIcon] = {}
        self._edit_mode: bool = False

        self._expanded: Optional[QWidget] = None
        self._grid_host: Optional[QWidget] = None
        self._grid: Optional[QGridLayout] = None
        self._edit_btn: Optional[QPushButton] = None

    def start(self, ctx: ModuleContext) -> None:
        self.ctx = ctx
        self._load_items()
        ctx.event_bus.subscribe("files_dropped", self._on_files_dropped)

    def stop(self) -> None:
        if self.ctx:
            self.ctx.event_bus.unsubscribe("files_dropped", self._on_files_dropped)

    def is_active(self) -> bool:
        return True

    def expanded_view(self) -> Optional[QWidget]:
        if self._expanded is None:
            w = QWidget()
            root = QVBoxLayout(w)
            root.setContentsMargins(2, 2, 2, 2)
            root.setSpacing(6)

            bar = QHBoxLayout()
            hint = QLabel("Drop apps/folders/URLs onto island")
            hint.setProperty("muted", True)

            add_btn = QPushButton("+ App")
            add_btn.setFixedHeight(24)
            add_btn.clicked.connect(self._browse_add)

            url_btn = QPushButton("+ URL")
            url_btn.setFixedHeight(24)
            url_btn.clicked.connect(self._prompt_add_url)

            self._edit_btn = QPushButton("Reorder")
            self._edit_btn.setFixedHeight(24)
            self._edit_btn.setCheckable(True)
            self._edit_btn.toggled.connect(self._toggle_edit_mode)

            bar.addWidget(hint, 1)
            bar.addWidget(add_btn)
            bar.addWidget(url_btn)
            bar.addWidget(self._edit_btn)
            root.addLayout(bar)

            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QScrollArea.Shape.NoFrame)
            self._grid_host = QWidget()
            self._grid = QGridLayout(self._grid_host)
            self._grid.setContentsMargins(0, 0, 0, 0)
            self._grid.setSpacing(6)
            scroll.setWidget(self._grid_host)
            root.addWidget(scroll, 1)

            self._expanded = w
        self._rebuild_grid()
        return self._expanded

    def on_event(self, event: str, _data: Any) -> None:
        if event == "config_reloaded":
            self._load_items()
            self._rebuild_grid()

    def _load_items(self) -> None:
        raw = self.settings().get("items", [])
        cleaned: list[dict[str, str]] = []
        if isinstance(raw, list):
            for entry in raw:
                if isinstance(entry, dict) and entry.get("target"):
                    cleaned.append(
                        {
                            "name": str(entry.get("name") or self._derive_name(entry["target"])),
                            "target": str(entry["target"]),
                        }
                    )
        self._items = cleaned

    def _save_items(self) -> None:
        if self.ctx:
            self.ctx.config.set_value(
                list(self._items),
                "module_settings",
                "quick_apps",
                "items",
                save=True,
                emit=False,
            )

    @staticmethod
    def _derive_name(target: str) -> str:
        if target.startswith(("http://", "https://")):
            host = urlparse(target).netloc.removeprefix("www.")
            return host or target[:18]
        p = Path(target)
        return p.stem or p.name or target

    def _get_icon(self, target: str) -> QIcon:
        if target in self._icon_cache:
            return self._icon_cache[target]
        if target.startswith(("http://", "https://")):
            icon = QIcon()
        else:
            p = Path(target)
            if p.exists():
                icon = self._icon_provider.icon(QFileInfo(str(p)))
            else:
                icon = QIcon()
        self._icon_cache[target] = icon
        return icon

    def _rebuild_grid(self) -> None:
        if self._grid is None:
            return
        while self._grid.count() > 0:
            item = self._grid.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        if not self._items:
            lbl = QLabel("No quick apps yet.\nDrag & drop an .exe, folder, script, or URL here!")
            lbl.setProperty("muted", True)
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._grid.addWidget(lbl, 0, 0)
            return

        fg = str(self.ctx.theme.data.get("text_primary", "#F4F6FB")) if self.ctx else "#F4F6FB"
        cols = 4
        for idx, entry in enumerate(self._items):
            r, c = divmod(idx, cols)
            cell = QWidget()
            clay = QVBoxLayout(cell)
            clay.setContentsMargins(2, 2, 2, 2)
            clay.setSpacing(2)

            btn = QPushButton(entry["name"][:12])
            btn.setToolTip(entry["target"])
            icon = self._get_icon(entry["target"])
            if not icon.isNull():
                btn.setIcon(icon)
            elif entry["target"].startswith(("http://", "https://")):
                btn.setIcon(make_icon("globe", fg, 14))
            btn.setFixedHeight(34)
            btn.clicked.connect(lambda _=False, t=entry["target"]: self._launch(t))
            clay.addWidget(btn)

            if self._edit_mode:
                controls = QHBoxLayout()
                controls.setSpacing(2)
                left_b = QPushButton("")
                left_b.setFixedSize(22, 18)
                left_b.setIcon(make_icon("chevron_left", fg, 11))
                left_b.setToolTip("Move left")
                left_b.setEnabled(idx > 0)
                left_b.clicked.connect(lambda _=False, i=idx: self._move_item(i, -1))

                del_b = QPushButton("")
                del_b.setFixedSize(22, 18)
                del_b.setIcon(make_icon("close", fg, 11))
                del_b.setToolTip("Remove shortcut")
                del_b.clicked.connect(lambda _=False, i=idx: self._remove_item(i))

                right_b = QPushButton("")
                right_b.setFixedSize(22, 18)
                right_b.setIcon(make_icon("chevron_right", fg, 11))
                right_b.setToolTip("Move right")
                right_b.setEnabled(idx < len(self._items) - 1)
                right_b.clicked.connect(lambda _=False, i=idx: self._move_item(i, 1))

                controls.addWidget(left_b)
                controls.addWidget(del_b)
                controls.addWidget(right_b)
                clay.addLayout(controls)

            self._grid.addWidget(cell, r, c)

    def _toggle_edit_mode(self, checked: bool) -> None:
        self._edit_mode = checked
        self._rebuild_grid()

    def _move_item(self, idx: int, delta: int) -> None:
        new_idx = idx + delta
        if 0 <= idx < len(self._items) and 0 <= new_idx < len(self._items):
            self._items[idx], self._items[new_idx] = self._items[new_idx], self._items[idx]
            self._save_items()
            self._rebuild_grid()

    def _remove_item(self, idx: int) -> None:
        if 0 <= idx < len(self._items):
            self._items.pop(idx)
            self._save_items()
            self._rebuild_grid()

    def _add_targets(self, targets: list[str]) -> None:
        existing = {e["target"] for e in self._items}
        added = False
        for raw in targets:
            t = raw.strip()
            if not t or t in existing:
                continue
            self._items.append({"name": self._derive_name(t), "target": t})
            existing.add(t)
            added = True
        if added:
            self._save_items()
            self._rebuild_grid()

    def _on_files_dropped(self, _event: str, paths: Any) -> None:
        if isinstance(paths, list):
            self._add_targets([str(p) for p in paths])

    def _browse_add(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self._expanded,
            "Select App or Script",
            "",
            "Executables & Scripts (*.exe *.lnk *.bat *.cmd *.ps1 *.py);;All Files (*.*)",
        )
        if path:
            self._add_targets([path])

    def _prompt_add_url(self) -> None:
        url, ok = QInputDialog.getText(self._expanded, "Add URL", "Enter URL (https://...):")
        if ok and url.strip():
            val = url.strip()
            if "://" not in val:
                val = "https://" + val
            self._add_targets([val])

    def _launch(self, target: str) -> None:
        try:
            if target.startswith(("http://", "https://")):
                QDesktopServices.openUrl(QUrl(target))
            elif target.lower().endswith(".ps1"):
                subprocess.Popen(
                    ["powershell.exe", "-ExecutionPolicy", "Bypass", "-File", target],
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            elif target.lower().endswith(".py"):
                subprocess.Popen(["pythonw", target])
            else:
                os.startfile(target)
        except Exception:
            log.exception("Failed launching quick app '%s'", target)
