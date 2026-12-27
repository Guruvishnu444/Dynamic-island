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
from edge_island.core.theme import THEME_COLORS
from edge_island.ui.widgets.icons import make_icon, make_pixmap
from edge_island.ui.widgets.scroll import RowLabel, add_empty_message, configure_list_scrolling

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

        add_btn = QPushButton("+  Add files")
        add_btn.setProperty("primary", True)
        add_btn.setFixedHeight(26)
        add_btn.clicked.connect(self._browse_add)

        prune_btn = QPushButton("Prune")
        self._prune_btn = prune_btn
        prune_btn.setFixedHeight(26)
        prune_btn.setToolTip("Remove entries whose file/folder no longer exists")
        prune_btn.clicked.connect(self.prune_missing)

        clr_btn = QPushButton("Clear")
        clr_btn.setProperty("destructive", True)
        self._clear_btn = clr_btn
        clr_btn.setFixedHeight(26)
        clr_btn.clicked.connect(self.clear_all)

        top.addWidget(self._count_lbl, 1)
        top.addWidget(add_btn)
        top.addWidget(prune_btn)
        top.addWidget(clr_btn)
        root.addLayout(top)

        self._list = _DraggableFileList()
        self._list.setProperty("embeddedRows", True)
        self._empty_hint = add_empty_message(self._list, self)
        self._empty_hint.set_message("Drop files here", "Drag them out to share or move them later")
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
        self._clear_btn.setEnabled(bool(self._paths))
        self._prune_btn.setEnabled(bool(self._paths))
        if self._count_lbl:
            self._count_lbl.setText(f"{len(self._paths)} / {MAX_TRAY_ITEMS} items")
            self._count_lbl.setToolTip("Drag a file out of the tray to use it")

        self._empty_hint.setVisible(not self._paths)
        if not self._paths:
            return

        palette = self.ctx.theme.page_data(self.id) if self.ctx else THEME_COLORS
        fg, muted = palette["text_primary"], palette["text_secondary"]

        for p_str in self._paths:
            p = Path(p_str)
            exists = p.exists()
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, p_str)

            row = QWidget()
            rlay = QHBoxLayout(row)
            rlay.setContentsMargins(6, 4, 6, 4)
            rlay.setSpacing(6)

            symbol = QLabel()
            icon = "folder" if exists and p.is_dir() else "file"
            symbol.setPixmap(make_pixmap(icon, palette["accent"] if exists else muted, 18))
            rlay.addWidget(symbol)
            name = p.name or p_str
            lbl = RowLabel(name if exists else f"{name} (missing)", keep_extension=True)
            lbl.setToolTip(p_str)
            if not exists:
                lbl.setStyleSheet(f"color: {muted};")
            rlay.addWidget(lbl, 1)

            open_b = QPushButton("Open")
            open_b.setFixedSize(50, 24)
            open_b.setEnabled(exists)
            open_b.clicked.connect(lambda _=False, path=p_str: self._open_path(path))

            del_b = QPushButton("")
            del_b.setFixedSize(24, 24)
            del_b.setProperty("destructive", True)
            del_b.setToolTip("Remove from tray")
            del_b.setIcon(make_icon("close", fg, 12))
            del_b.clicked.connect(lambda _=False, path=p_str: self._remove_path(path))

            for button in (open_b, del_b):
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.setAccessibleName(button.toolTip() or button.text())
                rlay.addWidget(button)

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
        except (OSError, ValueError, NotImplementedError):
            log.warning("Could not open selected tray file")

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
        except (OSError, ValueError, RecursionError):
            log.debug("Failed loading file_tray.json", exc_info=True)

    def _save(self) -> None:
        if self._tray_file is None:
            return
        try:
            self._tray_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._tray_file.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self._paths[:MAX_TRAY_ITEMS], indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self._tray_file)
        except (OSError, TypeError, ValueError, RecursionError):
            log.debug("Failed saving file_tray.json", exc_info=True)
