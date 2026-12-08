"""Temporary drag-and-drop File Tray shelf module (stores paths, never duplicates files)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Optional

from PySide6.QtCore import QMimeData, QPoint, Qt, QUrl
from PySide6.QtGui import QDrag, QDragEnterEvent, QDropEvent, QMouseEvent
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFileIconProvider,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from edge_island.core.logger import get_logger
from edge_island.core.module_base import IslandModule, ModuleContext
from edge_island.ui.widgets.icons import make_icon
from edge_island.ui.widgets.scroll import configure_list_scrolling

log = get_logger("modules.file_tray")

MAX_TRAY_ITEMS = 50


class _DraggableFileList(QListWidget):
    """QListWidget supporting dragging files OUT to Explorer, browsers, or chat apps."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._drag_start: Optional[QPoint] = None
        self.setAcceptDrops(True)
        configure_list_scrolling(self)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if (
            self._drag_start is not None
            and (event.buttons() & Qt.MouseButton.LeftButton)
            and (event.position().toPoint() - self._drag_start).manhattanLength() >= QApplication.startDragDistance()
        ):
            item = self.itemAt(self._drag_start)
            self._drag_start = None
            if item is not None:
                path_str = item.data(Qt.ItemDataRole.UserRole)
                if path_str and Path(str(path_str)).exists():
                    mime = QMimeData()
                    mime.setUrls([QUrl.fromLocalFile(str(path_str))])
                    drag = QDrag(self)
                    drag.setMimeData(mime)
                    drag.exec(Qt.DropAction.CopyAction)
                    return
        super().mouseMoveEvent(event)


class FileTrayModule(IslandModule):
    id = "file_tray"
    name = "File Tray"
    description = "Temporary drag-and-drop shelf for files and folders (stores references only)."
    priority = 41
    default_enabled = True

    def __init__(self) -> None:
        super().__init__()
        self._paths: list[str] = []
        self._tray_file: Optional[Path] = None
        self._icon_provider = QFileIconProvider()

        self._expanded: Optional[QWidget] = None
        self._list: Optional[_DraggableFileList] = None
        self._count_lbl: Optional[QLabel] = None

    def start(self, ctx: ModuleContext) -> None:
        self.ctx = ctx
        data_dir = ctx.data_dir or ctx.app_dir
        self._tray_file = data_dir / "file_tray.json"
        self._load()
        ctx.event_bus.subscribe("file_tray_dropped", self._on_files_dropped)
        ctx.event_bus.subscribe("island_state_changed", self._on_state_changed)

    def stop(self) -> None:
        if self.ctx:
            self.ctx.event_bus.unsubscribe("file_tray_dropped", self._on_files_dropped)
            self.ctx.event_bus.unsubscribe("island_state_changed", self._on_state_changed)

    def _on_state_changed(self, _event: str, state: Any) -> None:
        if state == "expanded" and self._expanded is not None:
            self._refresh_list()

    def _on_files_dropped(self, _event: str, paths: Any) -> None:
        if isinstance(paths, (list, tuple)):
            self.add_paths([str(p) for p in paths])

    def add_paths(self, paths: list[str]) -> None:
        changed = False
        for raw in paths:
            p = str(raw).strip()
            if not p:
                continue
            if p in self._paths:
                self._paths.remove(p)
            self._paths.insert(0, p)
            changed = True
        if len(self._paths) > MAX_TRAY_ITEMS:
            self._paths = self._paths[:MAX_TRAY_ITEMS]
        if changed:
            self._save()
            self._refresh_list()

    def prune_missing(self) -> int:
        before = len(self._paths)
        self._paths = [p for p in self._paths if Path(p).exists()]
        removed = before - len(self._paths)
        if removed > 0:
            self._save()
            self._refresh_list()
        return removed

    def clear_all(self) -> None:
        self._paths.clear()
        self._save()
        self._refresh_list()

    def expanded_view(self) -> Optional[QWidget]:
        if self._expanded is not None:
            return self._expanded

        w = QWidget()
        w.setAcceptDrops(True)
        w.dragEnterEvent = self._widget_drag_enter  # type: ignore[method-assign]
        w.dropEvent = self._widget_drop  # type: ignore[method-assign]

        root = QVBoxLayout(w)
        root.setContentsMargins(2, 2, 2, 2)
        root.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(6)
        self._count_lbl = QLabel("Drop files here or drag out")
        self._count_lbl.setProperty("muted", True)

        add_btn = QPushButton("Add")
        add_btn.setFixedHeight(22)
        add_btn.clicked.connect(self._browse_add)

        prune_btn = QPushButton("Prune")
        prune_btn.setFixedHeight(22)
        prune_btn.setToolTip("Remove entries whose file/folder no longer exists")
        prune_btn.clicked.connect(self.prune_missing)

        clr_btn = QPushButton("Clear")
        clr_btn.setFixedHeight(22)
        clr_btn.clicked.connect(self.clear_all)

        top.addWidget(self._count_lbl, 1)
        top.addWidget(add_btn)
        top.addWidget(prune_btn)
        top.addWidget(clr_btn)
        root.addLayout(top)

        self._list = _DraggableFileList()
        self._list.dragEnterEvent = self._widget_drag_enter  # type: ignore[method-assign]
        self._list.dropEvent = self._widget_drop  # type: ignore[method-assign]
        self._list.itemDoubleClicked.connect(self._open_item)
        root.addWidget(self._list, 1)

        self._expanded = w
        self._refresh_list()
        return w

    def _widget_drag_enter(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def _widget_drop(self, event: QDropEvent) -> None:
        if event.mimeData().hasUrls():
            paths = [u.toLocalFile() for u in event.mimeData().urls() if u.toLocalFile()]
            self.add_paths(paths)
            event.acceptProposedAction()

    def _browse_add(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self._expanded, "Add Files to File Tray")
        if files:
            self.add_paths(files)

    def _refresh_list(self) -> None:
        if self._list is None:
            return
        self._list.clear()
        if self._count_lbl:
            self._count_lbl.setText(f"{len(self._paths)}/{MAX_TRAY_ITEMS} items (drag out to drop)")

        if not self._paths:
            self._list.addItem(QListWidgetItem("Drag files over the edge line or here to shelf them."))
            return

        fg = str(self.ctx.theme.data.get("text_primary", "#FFFFFF")) if self.ctx else "#FFFFFF"
        muted = str(self.ctx.theme.data.get("text_secondary", "#9A9A9A")) if self.ctx else "#9A9A9A"

        for p_str in self._paths:
            p = Path(p_str)
            exists = p.exists()
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, p_str)

            row = QWidget()
            rlay = QHBoxLayout(row)
            rlay.setContentsMargins(4, 2, 4, 2)
            rlay.setSpacing(6)

            lbl = QLabel(p.name or p_str if exists else f"{p.name or p_str} (missing)")
            lbl.setToolTip(p_str)
            if not exists:
                lbl.setStyleSheet(f"color: {muted};")
            rlay.addWidget(lbl, 1)

            open_b = QPushButton("Open")
            open_b.setFixedSize(44, 22)
            open_b.setEnabled(exists)
            open_b.clicked.connect(lambda _=False, path=p_str: self._open_path(path))

            del_b = QPushButton("")
            del_b.setFixedSize(24, 22)
            del_b.setIcon(make_icon("close", fg, 12))
            del_b.clicked.connect(lambda _=False, path=p_str: self._remove_path(path))

            rlay.addWidget(open_b)
            rlay.addWidget(del_b)

            item.setSizeHint(row.sizeHint())
            self._list.addItem(item)
            self._list.setItemWidget(item, row)

    def _open_item(self, item: QListWidgetItem) -> None:
        p = item.data(Qt.ItemDataRole.UserRole)
        if p:
            self._open_path(str(p))

    @staticmethod
    def _open_path(path_str: str) -> None:
        try:
            if Path(path_str).exists():
                os.startfile(path_str)
        except Exception:
            log.warning("Could not open %s", path_str)

    def _remove_path(self, path_str: str) -> None:
        if path_str in self._paths:
            self._paths.remove(path_str)
            self._save()
            self._refresh_list()

    def _load(self) -> None:
        if self._tray_file is None or not self._tray_file.exists():
            return
        try:
            raw = json.loads(self._tray_file.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                self._paths = [str(x) for x in raw[:MAX_TRAY_ITEMS] if isinstance(x, str)]
        except Exception:
            log.debug("Failed loading file_tray.json", exc_info=True)

    def _save(self) -> None:
        if self._tray_file is None:
            return
        try:
            self._tray_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._tray_file.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self._paths[:MAX_TRAY_ITEMS], indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self._tray_file)
        except Exception:
            log.debug("Failed saving file_tray.json", exc_info=True)
