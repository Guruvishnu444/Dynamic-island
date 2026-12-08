"""Event-driven clipboard history manager respecting Windows password-manager exclusions."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import time
from typing import Optional

from PySide6.QtCore import QBuffer, QIODevice, Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from edge_island.core.activity_manager import Activity
from edge_island.core.logger import get_logger
from edge_island.core.module_base import IslandModule, ModuleContext
from edge_island.ui.widgets.icons import make_icon
from edge_island.ui.widgets.scroll import configure_list_scrolling

log = get_logger("modules.clipboard")

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_EXCLUSION_FORMATS = (
    "ExcludeClipboardContentFromMonitorProcessing",
    "CanIncludeInClipboardHistory",
)


def _is_clipboard_excluded() -> bool:
    """Return True if the current Windows clipboard carries password-manager exclusion formats."""
    try:
        for fmt_name in _EXCLUSION_FORMATS:
            fmt_id = _user32.RegisterClipboardFormatW(fmt_name)
            if fmt_id and _user32.IsClipboardFormatAvailable(fmt_id):
                return True
    except Exception:
        pass
    return False


@dataclass
class ClipEntry:
    id: str
    kind: str  # "text" | "url" | "image"
    text: str = ""
    image_path: str = ""
    image_bytes: bytes = field(default=b"", repr=False)
    pinned: bool = False
    created_at: float = field(default_factory=time.time)


class ClipboardModule(IslandModule):
    id = "clipboard"
    name = "Clipboard"
    description = "History of text, URLs, and images with tabs, search, and pinning."
    priority = 42
    default_enabled = True

    def __init__(self) -> None:
        super().__init__()
        self._entries: list[ClipEntry] = []
        self._history_file: Optional[Path] = None
        self._img_dir: Optional[Path] = None
        self._ignore_next: bool = False
        self._active_tab: str = "all"
        self._search_query: str = ""

        self._expanded: Optional[QWidget] = None
        self._search_box: Optional[QLineEdit] = None
        self._list: Optional[QListWidget] = None
        self._tab_buttons: dict[str, QPushButton] = {}

    def start(self, ctx: ModuleContext) -> None:
        self.ctx = ctx
        data_dir = ctx.data_dir or ctx.app_dir
        self._history_file = data_dir / "clipboard_history.json"
        self._img_dir = data_dir / "clipboard_images"
        if self._persist_enabled():
            self._img_dir.mkdir(parents=True, exist_ok=True)
            self._load_history()

        cb = QApplication.clipboard()
        if cb is not None:
            cb.dataChanged.connect(self._on_clipboard_changed)

    def _persist_enabled(self) -> bool:
        return bool(self.settings().get("persist_history", False))

    def stop(self) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            try:
                cb.dataChanged.disconnect(self._on_clipboard_changed)
            except Exception:
                pass
        if self.ctx:
            self.ctx.activity_manager.clear_source(self.id)

    def expanded_view(self) -> Optional[QWidget]:
        if self._expanded is None:
            w = QWidget()
            root = QVBoxLayout(w)
            root.setContentsMargins(2, 2, 2, 2)
            root.setSpacing(6)

            tabs = QHBoxLayout()
            tabs.setSpacing(4)
            for tab_id, label in (
                ("all", "All"),
                ("image", "Images"),
                ("url", "URLs"),
                ("text", "Text"),
                ("pinned", "Pinned"),
            ):
                b = QPushButton(label)
                b.setFixedHeight(22)
                b.setCheckable(True)
                b.setChecked(tab_id == self._active_tab)
                b.clicked.connect(lambda _=False, t=tab_id: self._select_tab(t))
                self._tab_buttons[tab_id] = b
                tabs.addWidget(b)
            root.addLayout(tabs)

            search_row = QHBoxLayout()
            self._search_box = QLineEdit()
            self._search_box.setPlaceholderText("Search clipboard...")
            self._search_box.textChanged.connect(self._on_search_changed)

            clear_btn = QPushButton("Clear")
            clear_btn.setFixedHeight(24)
            clear_btn.setToolTip("Clear unpinned items")
            clear_btn.clicked.connect(self._clear_unpinned)

            search_row.addWidget(self._search_box, 1)
            search_row.addWidget(clear_btn)
            root.addLayout(search_row)

            self._list = QListWidget()
            configure_list_scrolling(self._list)
            self._list.setFrameShape(QListWidget.Shape.NoFrame)
            self._list.setSpacing(3)
            root.addWidget(self._list, 1)

            self._expanded = w
        self._refresh_list()
        return self._expanded

    def _on_clipboard_changed(self) -> None:
        if self._ignore_next:
            self._ignore_next = False
            return
        if _is_clipboard_excluded():
            log.debug("Skipped clipboard item due to Windows exclusion format")
            return

        cb = QApplication.clipboard()
        if cb is None:
            return
        mime = cb.mimeData()
        if mime is None:
            return

        entry: Optional[ClipEntry] = None
        if mime.hasImage():
            img = cb.image()
            if not img.isNull():
                entry = self._store_image(img)
        elif mime.hasText():
            txt = cb.text()
            if txt and txt.strip():
                stripped = txt.strip()
                kind = "url" if stripped.startswith(("http://", "https://")) else "text"
                eid = hashlib.sha256(txt.encode("utf-8")).hexdigest()[:16]
                entry = ClipEntry(id=eid, kind=kind, text=txt[:20000])

        if entry is None:
            return

        # Deduplicate while preserving pinned status
        existing = next((e for e in self._entries if e.id == entry.id), None)
        if existing is not None:
            entry.pinned = existing.pinned
            self._entries.remove(existing)

        self._entries.insert(0, entry)
        self._enforce_limit()
        self._save_history()
        self._refresh_list()

        if self.settings().get("show_toast", True) and self.ctx:
            dur = int(self.ctx.config.get("activities", "clipboard_duration_ms", default=2200))
            preview = "Image copied" if entry.kind == "image" else entry.text.replace("\n", " ")[:40]
            self.ctx.activity_manager.push(
                Activity(
                    id="clipboard_toast",
                    source=self.id,
                    priority=70,
                    title=f"Copied: {preview}",
                    duration_ms=dur,
                )
            )

    def _store_image(self, img: QImage) -> Optional[ClipEntry]:
        if self._img_dir is None:
            return None
        max_kb = int(self.settings().get("max_image_kb", 1024))
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        img.save(buf, "PNG")
        raw = bytes(buf.data())
        if len(raw) > max_kb * 1024:
            scaled = img.scaled(800, 800, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            buf = QBuffer()
            buf.open(QIODevice.OpenModeFlag.WriteOnly)
            scaled.save(buf, "JPEG", 82)
            raw = bytes(buf.data())
            ext = "jpg"
        else:
            ext = "png"

        eid = hashlib.sha256(raw).hexdigest()[:16]
        if self._persist_enabled():
            self._img_dir.mkdir(parents=True, exist_ok=True)
            out = self._img_dir / f"{eid}.{ext}"
            out.write_bytes(raw)
            return ClipEntry(
                id=eid,
                kind="image",
                text=f"Image {img.width()}×{img.height()}",
                image_path=str(out),
            )
        return ClipEntry(
            id=eid,
            kind="image",
            text=f"Image {img.width()}×{img.height()}",
            image_bytes=raw,
        )

    def _enforce_limit(self) -> None:
        max_items = max(5, int(self.settings().get("max_items", 40)))
        pinned = [e for e in self._entries if e.pinned]
        unpinned = [e for e in self._entries if not e.pinned]
        keep_unpinned = max(0, max_items - len(pinned))
        dropped = unpinned[keep_unpinned:]
        for d in dropped:
            if d.image_path:
                try:
                    Path(d.image_path).unlink(missing_ok=True)
                except Exception:
                    pass
        self._entries = sorted(
            pinned + unpinned[:keep_unpinned],
            key=lambda e: (not e.pinned, -e.created_at),
        )

    def _select_tab(self, tab_id: str) -> None:
        self._active_tab = tab_id
        for tid, btn in self._tab_buttons.items():
            btn.setChecked(tid == tab_id)
        self._refresh_list()

    def _on_search_changed(self, text: str) -> None:
        self._search_query = text.strip().lower()
        self._refresh_list()

    def _refresh_list(self) -> None:
        if self._list is None:
            return
        self._list.clear()

        filtered = []
        for entry in self._entries:
            if self._active_tab == "pinned" and not entry.pinned:
                continue
            if self._active_tab in ("image", "url", "text") and entry.kind != self._active_tab:
                continue
            if self._search_query and self._search_query not in entry.text.lower():
                continue
            filtered.append(entry)

        if not filtered:
            empty = QListWidgetItem("No matching clipboard items.")
            self._list.addItem(empty)
            return

        for entry in filtered[:50]:
            item = QListWidgetItem()
            row = QWidget()
            rlay = QHBoxLayout(row)
            rlay.setContentsMargins(4, 2, 4, 2)
            rlay.setSpacing(6)

            if entry.kind == "image":
                pix = QPixmap()
                loaded = False
                if entry.image_bytes:
                    loaded = pix.loadFromData(entry.image_bytes)
                elif entry.image_path and Path(entry.image_path).exists():
                    loaded = pix.load(entry.image_path)
                if loaded and not pix.isNull():
                    thumb = QLabel()
                    thumb.setPixmap(
                        pix.scaled(
                            28, 28, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
                        )
                    )
                    rlay.addWidget(thumb)

            preview = entry.text.replace("\n", " ")[:48]
            lbl = QLabel(preview)
            lbl.setToolTip(entry.text[:500])
            rlay.addWidget(lbl, 1)

            fg = str(self.ctx.theme.data.get("text_primary", "#F4F6FB")) if self.ctx else "#F4F6FB"
            accent = str(self.ctx.theme.data.get("accent", "#5B8CFF")) if self.ctx else "#5B8CFF"

            copy_b = QPushButton("Copy")
            copy_b.setFixedSize(46, 22)
            copy_b.clicked.connect(lambda _=False, e=entry: self._copy_entry(e))

            pin_b = QPushButton("")
            pin_b.setFixedSize(26, 22)
            pin_b.setIcon(make_icon("pin_filled" if entry.pinned else "pin", accent if entry.pinned else fg, 13))
            pin_b.setToolTip("Unpin item" if entry.pinned else "Pin item")
            pin_b.clicked.connect(lambda _=False, e=entry: self._toggle_pin(e))

            del_b = QPushButton("")
            del_b.setFixedSize(24, 22)
            del_b.setIcon(make_icon("close", fg, 12))
            del_b.setToolTip("Delete item")
            del_b.clicked.connect(lambda _=False, e=entry: self._delete_entry(e))

            rlay.addWidget(copy_b)
            rlay.addWidget(pin_b)
            rlay.addWidget(del_b)

            item.setSizeHint(row.sizeHint())
            self._list.addItem(item)
            self._list.setItemWidget(item, row)

    def _copy_entry(self, entry: ClipEntry) -> None:
        cb = QApplication.clipboard()
        if cb is None:
            return
        self._ignore_next = True
        if entry.kind == "image":
            img = QImage()
            if entry.image_bytes:
                img.loadFromData(entry.image_bytes)
            elif entry.image_path and Path(entry.image_path).exists():
                img.load(entry.image_path)
            if not img.isNull():
                cb.setImage(img)
                return
        cb.setText(entry.text)

    def _toggle_pin(self, entry: ClipEntry) -> None:
        entry.pinned = not entry.pinned
        self._save_history()
        self._refresh_list()

    def _delete_entry(self, entry: ClipEntry) -> None:
        if entry in self._entries:
            self._entries.remove(entry)
        if entry.image_path:
            try:
                Path(entry.image_path).unlink(missing_ok=True)
            except Exception:
                pass
        self._save_history()
        self._refresh_list()

    def _clear_unpinned(self) -> None:
        for e in list(self._entries):
            if not e.pinned:
                if e.image_path:
                    try:
                        Path(e.image_path).unlink(missing_ok=True)
                    except Exception:
                        pass
                self._entries.remove(e)
        self._save_history()
        self._refresh_list()

    def _load_history(self) -> None:
        if not self._persist_enabled() or self._history_file is None or not self._history_file.exists():
            return
        try:
            raw = json.loads(self._history_file.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                valid_fields = {"id", "kind", "text", "image_path", "pinned", "created_at"}
                self._entries = [
                    ClipEntry(**{k: v for k, v in item.items() if k in valid_fields})
                    for item in raw
                    if isinstance(item, dict)
                ]
        except Exception:
            log.debug("Failed loading clipboard history", exc_info=True)

    def _save_history(self) -> None:
        if not self._persist_enabled() or self._history_file is None:
            return
        try:
            self._history_file.parent.mkdir(parents=True, exist_ok=True)
            serialized = [
                {
                    "id": e.id,
                    "kind": e.kind,
                    "text": e.text,
                    "image_path": e.image_path,
                    "pinned": e.pinned,
                    "created_at": e.created_at,
                }
                for e in self._entries
            ]
            self._history_file.write_text(
                json.dumps(serialized, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception:
            log.debug("Failed saving clipboard history", exc_info=True)
