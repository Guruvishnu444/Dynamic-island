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
from edge_island.core.theme import THEME_COLORS
from edge_island.core.persistence import atomic_write_text
from edge_island.ui.widgets.icons import make_icon, make_pixmap
from edge_island.ui.widgets.scroll import RowLabel, add_empty_message, configure_list_scrolling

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
        log.debug("Windows clipboard format check failed", exc_info=True)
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
            except (RuntimeError, TypeError):
                log.debug("Clipboard signal already disconnected", exc_info=True)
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
                b.setFixedHeight(25)
                b.setProperty("small", True)
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.setCheckable(True)
                b.setChecked(tab_id == self._active_tab)
                b.clicked.connect(lambda _=False, t=tab_id: self._select_tab(t))
                self._tab_buttons[tab_id] = b
                tabs.addWidget(b)
            root.addLayout(tabs)

            search_row = QHBoxLayout()
            self._search_box = QLineEdit()
            self._search_box.setClearButtonEnabled(True)
            self._search_box.setPlaceholderText("Search clipboard...")
            self._search_box.textChanged.connect(self._on_search_changed)

            clear_btn = QPushButton("Clear")
            self._clear_btn = clear_btn
            clear_btn.setProperty("destructive", True)
            clear_btn.setFixedHeight(24)
            clear_btn.setToolTip("Clear unpinned items")
            clear_btn.clicked.connect(self._clear_unpinned)

            search_row.addWidget(self._search_box, 1)
            search_row.addWidget(clear_btn)
            root.addLayout(search_row)

            self._list = QListWidget()
            self._list.setProperty("embeddedRows", True)
            configure_list_scrolling(self._list)
            self._empty_hint = add_empty_message(self._list, self)
            self._list.setFrameShape(QListWidget.Shape.NoFrame)
            self._list.setSpacing(1)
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
            # Clipboard contents may be secrets. Keep copied values out of the UI toast.
            preview = {"image": "Image copied", "url": "Link copied"}.get(entry.kind, "Text copied")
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
            self._delete_image(d.image_path)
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

        self._clear_btn.setEnabled(any(not entry.pinned for entry in self._entries))
        self._empty_hint.setVisible(not filtered)
        if not filtered:
            if self._search_query:
                self._empty_hint.set_message("No matches", "Try a different search or filter")
            elif self._active_tab == "pinned":
                self._empty_hint.set_message("No pinned items", "Pin a clip to keep it here")
            else:
                self._empty_hint.set_message("No clips yet", "Copy text, a link or an image to get started")
            return

        palette = self.ctx.theme.page_data(self.id) if self.ctx else THEME_COLORS
        fg, accent = palette["text_primary"], palette["accent"]
        for entry in filtered[:50]:
            item = QListWidgetItem()
            row = QWidget()
            rlay = QHBoxLayout(row)
            rlay.setContentsMargins(6, 3, 6, 3)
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
            else:
                symbol = QLabel()
                symbol.setPixmap(make_pixmap("globe" if entry.kind == "url" else "clipboard", accent, 16))
                rlay.addWidget(symbol)

            preview = entry.text.replace("\n", " ")[:500]
            lbl = RowLabel(preview)
            lbl.setToolTip(entry.text[:500])
            rlay.addWidget(lbl, 1)

            copy_b = QPushButton("Copy")
            copy_b.setFixedSize(50, 24)
            copy_b.clicked.connect(lambda _=False, e=entry: self._copy_entry(e))

            pin_b = QPushButton("")
            pin_b.setFixedSize(26, 24)
            pin_b.setIcon(make_icon("pin_filled" if entry.pinned else "pin", accent if entry.pinned else fg, 14))
            pin_b.setToolTip("Unpin item" if entry.pinned else "Pin item")
            pin_b.clicked.connect(lambda _=False, e=entry: self._toggle_pin(e))

            del_b = QPushButton("")
            del_b.setFixedSize(24, 24)
            del_b.setProperty("destructive", True)
            del_b.setIcon(make_icon("close", fg, 12))
            del_b.setToolTip("Delete item")
            del_b.clicked.connect(lambda _=False, e=entry: self._delete_entry(e))

            for button in (copy_b, pin_b, del_b):
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.setAccessibleName(button.toolTip() or button.text())
                rlay.addWidget(button)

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
        self._delete_image(entry.image_path)
        self._save_history()
        self._refresh_list()

    def _clear_unpinned(self) -> None:
        for e in list(self._entries):
            if not e.pinned:
                self._delete_image(e.image_path)
                self._entries.remove(e)
        self._save_history()
        self._refresh_list()

    def _load_history(self) -> None:
        if not self._persist_enabled() or self._history_file is None or not self._history_file.exists():
            return
        try:
            if self._history_file.stat().st_size > 10_000_000:
                raise ValueError("clipboard history exceeds the 10 MB limit")
            raw = json.loads(self._history_file.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                entries: list[ClipEntry] = []
                for item in raw[:500]:
                    if not isinstance(item, dict) or item.get("kind") not in ("text", "url", "image"):
                        continue
                    text = item.get("text", "")
                    eid = item.get("id", "")
                    if not isinstance(text, str) or not isinstance(eid, str) or len(eid) > 64:
                        continue
                    image_path = item.get("image_path", "")
                    if not isinstance(image_path, str) or not self._is_owned_image(image_path):
                        image_path = ""
                    created = item.get("created_at", time.time())
                    if isinstance(created, bool) or not isinstance(created, (int, float)):
                        created = time.time()
                    entries.append(ClipEntry(
                        id=eid,
                        kind=item["kind"],
                        text=text[:20000],
                        image_path=image_path,
                        pinned=bool(item.get("pinned", False)),
                        created_at=float(created),
                    ))
                self._entries = entries
        except (OSError, ValueError, OverflowError, RecursionError):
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
            atomic_write_text(self._history_file, json.dumps(serialized, ensure_ascii=False))
        except (OSError, TypeError, ValueError, RecursionError):
            log.debug("Failed saving clipboard history", exc_info=True)

    def _is_owned_image(self, image_path: str) -> bool:
        if self._img_dir is None or not image_path:
            return False
        try:
            candidate = Path(image_path).resolve()
            root = self._img_dir.resolve()
            return candidate.parent == root and candidate.suffix.lower() in (".png", ".jpg")
        except (OSError, RuntimeError):
            return False

    def _delete_image(self, image_path: str) -> None:
        if not self._is_owned_image(image_path):
            return
        try:
            Path(image_path).unlink(missing_ok=True)
        except OSError:
            pass
