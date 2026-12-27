"""Local-only Sticky Notes module with checklists, floating windows, reminders, and export."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import time
from typing import Any, Callable, Optional
import unicodedata
import uuid

from PySide6.QtCore import QPoint, QTimer, Qt, Signal
from PySide6.QtGui import QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from edge_island.core.activity_manager import Activity
from edge_island.core.logger import get_logger
from edge_island.core.module_base import IslandModule, ModuleContext
from edge_island.core.theme import NOTE_PALETTES, THEME_COLORS, contrast_text_for
from edge_island.core.winutil import apply_tool_window_style
from edge_island.ui.widgets.icons import make_icon
from edge_island.ui.widgets.scroll import add_empty_message, configure_list_scrolling

log = get_logger("modules.sticky_notes")

MAX_NOTES = 500
MAX_NOTE_CHARS = 20000

def normalize_search_text(text: str) -> str:
    """Fold Unicode to NFKD ASCII-stripped lowercase for diacritic-insensitive search."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return stripped.casefold()


def _unicode_note_font(size_px: int = 12) -> QFont:
    f = QFont()
    f.setFamilies(["Segoe UI Variable", "Segoe UI", "Arial Unicode MS", "Nirmala UI", "sans-serif"])
    f.setPixelSize(size_px)
    return f


@dataclass
class ChecklistItem:
    text: str
    done: bool = False


@dataclass
class StickyNote:
    id: str
    title: str = ""
    body: str = ""
    mode: str = "text"  # "text" | "checklist"
    items: list[dict[str, Any]] = field(default_factory=list)
    color_name: str = "Ink"
    pinned: bool = False
    floating: bool = False
    float_geom: Optional[list[int]] = None  # [x, y, w, h]
    reminder_at: Optional[float] = None
    updated_at: float = field(default_factory=time.time)

    def normalized_items(self) -> list[ChecklistItem]:
        out: list[ChecklistItem] = []
        for raw in self.items:
            if isinstance(raw, dict):
                out.append(ChecklistItem(text=str(raw.get("text", "")), done=bool(raw.get("done", False))))
        return out


class FloatingStickyWindow(QWidget):
    """Detached lightweight desktop sticky note synced cleanly with StickyNotesModule."""

    changed = Signal(str)
    closed_floating = Signal(str)

    def __init__(
        self,
        note: StickyNote,
        color_hex: str,
        on_save_geom: Callable[[str, list[int]], None],
    ) -> None:
        super().__init__(None)
        self.note_id = note.id
        self._on_save_geom = on_save_geom
        self._drag_offset: Optional[QPoint] = None
        self._updating = False

        self.setWindowTitle(note.title or "Sticky Note")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )

        geom = note.float_geom
        if isinstance(geom, list) and len(geom) == 4:
            self.setGeometry(int(geom[0]), int(geom[1]), max(180, int(geom[2])), max(160, int(geom[3])))
        else:
            self.resize(220, 220)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 10)
        lay.setSpacing(6)

        hdr = QHBoxLayout()
        hdr.setSpacing(4)
        self._title_edit = QLineEdit(note.title, self)
        self._title_edit.setPlaceholderText("Note title...")
        self._title_edit.setFont(_unicode_note_font(12))
        self._title_edit.textEdited.connect(self._emit_edit)

        close_btn = QPushButton("x", self)
        close_btn.setFixedSize(20, 20)
        close_btn.setToolTip("Dock note back to Edge Island")
        close_btn.clicked.connect(self._on_close_btn)
        hdr.addWidget(self._title_edit, 1)
        hdr.addWidget(close_btn)
        lay.addLayout(hdr)

        self._body_edit = QPlainTextEdit(self)
        self._body_edit.setFont(_unicode_note_font(12))
        self._body_edit.setPlaceholderText("Write note...")
        self._body_edit.textChanged.connect(self._emit_edit)
        lay.addWidget(self._body_edit, 1)

        self.sync_from_note(note, color_hex)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        apply_tool_window_style(int(self.winId()), no_activate=False)

    def sync_from_note(self, note: StickyNote, color_hex: str) -> None:
        self._updating = True
        try:
            fg = contrast_text_for(color_hex)
            self.setStyleSheet(
                f"""
                FloatingStickyWindow {{
                    background-color: {color_hex};
                    color: {fg};
                }}
                QLineEdit, QPlainTextEdit {{
                    background: transparent;
                    color: {fg};
                    border: none;
                }}
                QPushButton {{
                    background: transparent;
                    color: {fg};
                    border: none;
                    font-weight: 600;
                }}
                """
            )
            if self._title_edit.text() != note.title:
                self._title_edit.setText(note.title)
            text = note.body
            if note.mode == "checklist":
                text = "\n".join(
                    f"[{'x' if it.done else ' '}] {it.text}" for it in note.normalized_items()
                )
            if self._body_edit.toPlainText() != text:
                self._body_edit.setPlainText(text)
        finally:
            self._updating = False

    def read_edits(self, note: StickyNote) -> None:
        note.title = self._title_edit.text()[:200]
        raw = self._body_edit.toPlainText()[:MAX_NOTE_CHARS]
        if note.mode == "checklist":
            items = []
            for line in raw.splitlines():
                s = line.strip()
                if s.startswith(("[x]", "[X]", "- [x]", "- [X]")):
                    txt = s.split("]", 1)[1].strip()
                    if txt:
                        items.append({"text": txt, "done": True})
                elif s.startswith(("[ ]", "- [ ]")):
                    txt = s.split("]", 1)[1].strip()
                    if txt:
                        items.append({"text": txt, "done": False})
                elif s:
                    items.append({"text": s, "done": False})
            note.items = items
        else:
            note.body = raw
        note.updated_at = time.time()

    def _emit_edit(self) -> None:
        if not self._updating:
            self.changed.emit(self.note_id)

    def _on_close_btn(self) -> None:
        self.closed_floating.emit(self.note_id)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and event.position().y() <= 34:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_offset is not None:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._drag_offset is not None:
            self._drag_offset = None
            g = self.geometry()
            self._on_save_geom(self.note_id, [g.x(), g.y(), g.width(), g.height()])
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        g = self.geometry()
        self._on_save_geom(self.note_id, [g.x(), g.y(), g.width(), g.height()])


class StickyNotesModule(IslandModule):
    id = "sticky_notes"
    name = "Sticky Notes"
    description = "Local quick notes, checklists, desktop stickies, reminders, and Markdown export."
    priority = 45
    default_enabled = True

    def __init__(self) -> None:
        super().__init__()
        self._notes: list[StickyNote] = []
        self._notes_file: Optional[Path] = None
        self._active_note_id: Optional[str] = None
        self._search_query: str = ""
        self._floating_windows: dict[str, FloatingStickyWindow] = {}
        self._fullscreen_hidden: bool = False
        self._syncing_editor: bool = False

        self._save_timer = QTimer()
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(400)
        self._save_timer.timeout.connect(self._flush_save)

        # Single timer computing delay to earliest upcoming reminder (zero polling)
        self._reminder_timer = QTimer()
        self._reminder_timer.setSingleShot(True)
        self._reminder_timer.timeout.connect(self._on_reminder_due)

        self._expanded: Optional[QWidget] = None
        self._stack: Optional[QStackedWidget] = None
        self._list_page: Optional[QWidget] = None
        self._editor_page: Optional[QWidget] = None
        self._search_edit: Optional[QLineEdit] = None
        self._notes_list: Optional[QListWidget] = None

        self._title_edit: Optional[QLineEdit] = None
        self._body_stack: Optional[QStackedWidget] = None
        self._text_edit: Optional[QPlainTextEdit] = None
        self._check_container: Optional[QWidget] = None
        self._check_layout: Optional[QVBoxLayout] = None
        self._check_add_edit: Optional[QLineEdit] = None
        self._mode_btn: Optional[QPushButton] = None
        self._pin_btn: Optional[QPushButton] = None
        self._color_btn: Optional[QPushButton] = None
        self._rem_btn: Optional[QPushButton] = None
        self._float_btn: Optional[QPushButton] = None

    def start(self, ctx: ModuleContext) -> None:
        self.ctx = ctx
        data_dir = ctx.data_dir or ctx.app_dir
        self._notes_file = data_dir / "notes.json"
        self._load_notes()

        ctx.event_bus.subscribe("quick_note_requested", self._on_quick_note)
        ctx.event_bus.subscribe("fullscreen_hidden", self._on_fullscreen_hidden)
        ctx.event_bus.subscribe("theme_reloaded", self._on_theme_reloaded)

        self._restore_floating_windows()
        self._reschedule_reminder()

    def stop(self) -> None:
        self._save_timer.stop()
        self._reminder_timer.stop()
        self._flush_save()
        for fw in list(self._floating_windows.values()):
            fw.close()
            fw.deleteLater()
        self._floating_windows.clear()
        if self.ctx:
            self.ctx.event_bus.unsubscribe("quick_note_requested", self._on_quick_note)
            self.ctx.event_bus.unsubscribe("fullscreen_hidden", self._on_fullscreen_hidden)
            self.ctx.event_bus.unsubscribe("theme_reloaded", self._on_theme_reloaded)
            self.ctx.activity_manager.clear_source(self.id)

    def on_event(self, event: str, _data: Any) -> None:
        if event == "config_reloaded":
            self._refresh_palette_styles()

    def _palette(self) -> list[tuple[str, str]]:
        mode = str(self.settings().get("palette", "monochrome")).lower()
        return NOTE_PALETTES["classic" if mode == "classic" else "monochrome"]

    def _resolve_color_hex(self, color_name: str) -> str:
        pal = self._palette()
        for name, hx in pal:
            if name.lower() == color_name.lower():
                return hx
        return pal[-1][1]

    def _load_notes(self) -> None:
        if self._notes_file is None or not self._notes_file.exists():
            self._notes = []
            return
        try:
            raw = json.loads(self._notes_file.read_text(encoding="utf-8"))
            if not isinstance(raw, list):
                raise ValueError("notes.json root must be a list")
            self._notes = self._parse_note_list(raw)
        except (OSError, ValueError, RecursionError):
            ts = int(time.time())
            corrupt = self._notes_file.with_name(f"notes.corrupt.{ts}.json")
            try:
                os.replace(self._notes_file, corrupt)
            except OSError:
                log.debug("Could not move the damaged notes file aside", exc_info=True)
            bak = self._notes_file.with_suffix(".json.bak")
            loaded_bak = False
            if bak.exists():
                try:
                    raw_b = json.loads(bak.read_text(encoding="utf-8"))
                    if isinstance(raw_b, list):
                        self._notes = self._parse_note_list(raw_b)
                        loaded_bak = True
                except (OSError, ValueError, RecursionError):
                    log.debug("Could not load the previous notes backup", exc_info=True)
            if not loaded_bak:
                self._notes = []
            log.warning("Corrupt notes.json moved to %s (restored_bak=%s)", corrupt.name, loaded_bak)
            if self.ctx:
                self.ctx.activity_manager.push(
                    Activity(
                        id="notes_corrupt_notice",
                        source=self.id,
                        priority=85,
                        title="Notes file corrupted",
                        subtitle="Backup created" if not loaded_bak else "Restored from backup",
                        duration_ms=4000,
                    )
                )

    @staticmethod
    def _parse_note_list(raw: list[Any]) -> list[StickyNote]:
        valid_fields = {
            "id", "title", "body", "mode", "items", "color_name",
            "pinned", "floating", "float_geom", "reminder_at", "updated_at",
        }
        out: list[StickyNote] = []
        for entry in raw[:MAX_NOTES]:
            if not isinstance(entry, dict):
                continue
            cleaned = {k: v for k, v in entry.items() if k in valid_fields}
            if "id" not in cleaned:
                cleaned["id"] = uuid.uuid4().hex[:12]
            note = StickyNote(**cleaned)
            note.body = str(note.body)[:MAX_NOTE_CHARS]
            out.append(note)
        return out

    def _schedule_save(self) -> None:
        self._save_timer.start()

    def _flush_save(self) -> None:
        if self._notes_file is None:
            return
        try:
            self._notes_file.parent.mkdir(parents=True, exist_ok=True)
            if self._notes_file.exists():
                bak = self._notes_file.with_suffix(".json.bak")
                try:
                    bak.write_bytes(self._notes_file.read_bytes())
                except OSError:
                    log.debug("Could not back up the previous notes file", exc_info=True)
            tmp = self._notes_file.with_suffix(".json.tmp")
            payload = [asdict(n) for n in self._notes[:MAX_NOTES]]
            tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self._notes_file)
        except (OSError, TypeError, ValueError, RecursionError):
            log.exception("Failed saving notes.json")

    def create_note(
        self,
        title: str = "",
        body: str = "",
        mode: str = "text",
        open_editor: bool = True,
    ) -> StickyNote:
        if len(self._notes) >= MAX_NOTES:
            # Prune oldest non-pinned non-floating note if full
            candidates = [n for n in self._notes if not n.pinned and not n.floating]
            if candidates:
                victim = min(candidates, key=lambda n: n.updated_at)
                self._notes.remove(victim)
        note = StickyNote(
            id=uuid.uuid4().hex[:12],
            title=title[:200],
            body=body[:MAX_NOTE_CHARS],
            mode=mode,
            color_name=self._palette()[-1][0],
            updated_at=time.time(),
        )
        self._notes.insert(0, note)
        self._schedule_save()
        self._refresh_list()
        if open_editor:
            self._open_note(note.id)
        return note

    def paste_clipboard_as_note(self) -> Optional[StickyNote]:
        cb = QApplication.clipboard()
        if cb is None:
            return None
        txt = (cb.text() or "").strip()
        if not txt:
            return None
        first_line = txt.splitlines()[0][:60]
        return self.create_note(title=first_line, body=txt, mode="text", open_editor=True)

    def _get_note(self, note_id: Optional[str]) -> Optional[StickyNote]:
        if not note_id:
            return None
        return next((n for n in self._notes if n.id == note_id), None)

    def expanded_view(self) -> Optional[QWidget]:
        if self._expanded is not None:
            return self._expanded

        w = QWidget()
        root = QVBoxLayout(w)
        root.setContentsMargins(2, 2, 2, 2)
        root.setSpacing(6)

        self._stack = QStackedWidget(w)
        root.addWidget(self._stack, 1)

        # Ctrl+Shift+V paste-as-note inside expanded window
        paste_sc = QShortcut(QKeySequence("Ctrl+Shift+V"), w)
        paste_sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        paste_sc.activated.connect(self.paste_clipboard_as_note)

        # Page 0: Notes List
        self._list_page = QWidget(self._stack)
        l_lay = QVBoxLayout(self._list_page)
        l_lay.setContentsMargins(0, 0, 0, 0)
        l_lay.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(6)
        new_btn = QPushButton(" New")
        new_btn.setProperty("primary", True)
        new_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        new_btn.clicked.connect(lambda: self.create_note(open_editor=True))

        self._search_edit = QLineEdit()
        self._search_edit.setClearButtonEnabled(True)
        self._search_edit.setPlaceholderText("Search notes...")
        self._search_edit.setFont(_unicode_note_font(12))
        self._search_edit.textChanged.connect(self._on_search_changed)

        more_btn = QPushButton("")
        more_btn.setFixedSize(26, 26)
        more_btn.setToolTip("Paste note, Export Markdown, Backup / Restore")
        more_btn.clicked.connect(lambda: self._show_more_menu(more_btn))

        self._new_btn = new_btn
        self._more_btn = more_btn
        top.addWidget(new_btn)
        top.addWidget(self._search_edit, 1)
        top.addWidget(more_btn)
        l_lay.addLayout(top)

        self._notes_list = QListWidget()
        configure_list_scrolling(self._notes_list)
        self._empty_hint = add_empty_message(self._notes_list, self)
        self._notes_list.itemClicked.connect(self._on_list_item_clicked)
        l_lay.addWidget(self._notes_list, 1)

        # Page 1: Note Editor
        self._editor_page = QWidget(self._stack)
        e_lay = QVBoxLayout(self._editor_page)
        e_lay.setContentsMargins(0, 0, 0, 0)
        e_lay.setSpacing(6)

        bar = QHBoxLayout()
        bar.setSpacing(4)
        self._back_btn = QPushButton("")
        self._back_btn.setFixedSize(26, 26)
        self._back_btn.setToolTip("Back to notes list")
        self._back_btn.clicked.connect(self._show_list)

        self._title_edit = QLineEdit()
        self._title_edit.setPlaceholderText("Title...")
        self._title_edit.setFont(_unicode_note_font(12))
        self._title_edit.textEdited.connect(self._on_editor_changed)

        self._mode_btn = QPushButton("")
        self._mode_btn.setFixedSize(26, 26)
        self._mode_btn.setToolTip("Toggle Text / Checklist mode")
        self._mode_btn.clicked.connect(self._toggle_mode)

        self._pin_btn = QPushButton("")
        self._pin_btn.setFixedSize(26, 26)
        self._pin_btn.setToolTip("Pin note to top")
        self._pin_btn.clicked.connect(self._toggle_pin_note)

        self._color_btn = QPushButton("")
        self._color_btn.setFixedSize(26, 26)
        self._color_btn.setToolTip("Cycle note color")
        self._color_btn.clicked.connect(self._cycle_color)

        self._rem_btn = QPushButton("")
        self._rem_btn.setFixedSize(26, 26)
        self._rem_btn.setToolTip("Set or clear reminder")
        self._rem_btn.clicked.connect(lambda: self._show_reminder_menu(self._rem_btn))

        self._float_btn = QPushButton("")
        self._float_btn.setFixedSize(26, 26)
        self._float_btn.setToolTip("Pop out as floating sticky window")
        self._float_btn.clicked.connect(self._toggle_floating_active)

        self._del_btn = QPushButton("")
        self._del_btn.setProperty("destructive", True)
        self._del_btn.setFixedSize(26, 26)
        self._del_btn.setToolTip("Delete note")
        self._del_btn.clicked.connect(self._delete_active_note)

        bar.addWidget(self._back_btn)
        bar.addWidget(self._title_edit, 1)
        bar.addWidget(self._mode_btn)
        bar.addWidget(self._pin_btn)
        bar.addWidget(self._color_btn)
        bar.addWidget(self._rem_btn)
        bar.addWidget(self._float_btn)
        bar.addWidget(self._del_btn)
        e_lay.addLayout(bar)

        self._body_stack = QStackedWidget(self._editor_page)
        self._text_edit = QPlainTextEdit()
        self._text_edit.setPlaceholderText("Write note... (Ctrl+Shift+V pastes clipboard as note)")
        self._text_edit.setFont(_unicode_note_font(12))
        self._text_edit.textChanged.connect(self._on_editor_changed)
        self._body_stack.addWidget(self._text_edit)

        chk_wrap = QWidget()
        cw_lay = QVBoxLayout(chk_wrap)
        cw_lay.setContentsMargins(0, 0, 0, 0)
        cw_lay.setSpacing(4)

        chk_scroll = QScrollArea()
        chk_scroll.setWidgetResizable(True)
        chk_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._check_container = QWidget()
        self._check_layout = QVBoxLayout(self._check_container)
        self._check_layout.setContentsMargins(2, 2, 2, 2)
        self._check_layout.setSpacing(3)
        self._check_layout.addStretch(1)
        chk_scroll.setWidget(self._check_container)
        cw_lay.addWidget(chk_scroll, 1)

        add_row = QHBoxLayout()
        self._check_add_edit = QLineEdit()
        self._check_add_edit.setPlaceholderText("Add checklist item and press Enter...")
        self._check_add_edit.setFont(_unicode_note_font(12))
        self._check_add_edit.returnPressed.connect(self._add_checklist_item)
        add_row.addWidget(self._check_add_edit, 1)
        cw_lay.addLayout(add_row)
        self._body_stack.addWidget(chk_wrap)

        e_lay.addWidget(self._body_stack, 1)

        self._stack.addWidget(self._list_page)
        self._stack.addWidget(self._editor_page)

        self._expanded = w
        self._sync_icons()
        self._refresh_list()
        return w

    def _fg_hex(self) -> str:
        return str(self.ctx.theme.data.get("text_primary", THEME_COLORS["text_primary"])) if self.ctx else THEME_COLORS["text_primary"]

    def _accent_hex(self) -> str:
        return self.ctx.theme.page_accents(self.id)[0] if self.ctx else THEME_COLORS["accent"]

    def _sync_icons(self) -> None:
        if not self._expanded:
            return
        fg = self._fg_hex()
        accent = self._accent_hex()
        self._new_btn.setIcon(make_icon("plus", contrast_text_for(accent), 13))
        self._more_btn.setIcon(make_icon("more", fg, 14))
        self._back_btn.setIcon(make_icon("back", fg, 14))
        self._mode_btn.setIcon(make_icon("checklist", fg, 14))
        note = self._get_note(self._active_note_id)
        pinned = bool(note and note.pinned)
        self._pin_btn.setIcon(make_icon("pin_filled" if pinned else "pin", fg, 14))
        self._color_btn.setIcon(make_icon("palette", fg, 14))
        self._rem_btn.setIcon(make_icon("bell", accent if (note and note.reminder_at) else fg, 14))
        self._float_btn.setIcon(make_icon("popout", fg, 14))
        danger = self.ctx.theme.color("danger") if self.ctx else THEME_COLORS["danger"]
        self._del_btn.setIcon(make_icon("trash", danger, 14))

    def _on_theme_reloaded(self, _event: str, _data: Any) -> None:
        self._sync_icons()
        self._refresh_palette_styles()

    def _refresh_palette_styles(self) -> None:
        for note_id, fw in list(self._floating_windows.items()):
            note = self._get_note(note_id)
            if note is not None:
                fw.sync_from_note(note, self._resolve_color_hex(note.color_name))

    def _on_search_changed(self, text: str) -> None:
        self._search_query = normalize_search_text(text.strip())
        self._refresh_list()

    def _refresh_list(self) -> None:
        if self._notes_list is None:
            return
        self._notes_list.clear()
        ordered = sorted(self._notes, key=lambda n: (not n.pinned, -n.updated_at))
        matches: list[StickyNote] = []
        for note in ordered:
            if self._search_query:
                hay = normalize_search_text(
                    note.title + " " + note.body + " " + " ".join(it.text for it in note.normalized_items())
                )
                if self._search_query not in hay:
                    continue
            matches.append(note)

        self._empty_hint.setVisible(not matches)
        if not matches:
            if self._search_query:
                self._empty_hint.set_message("No matching notes", "Try a different search")
            else:
                self._empty_hint.set_message("No notes yet", "Select New to write a note or make a checklist")
            return

        for note in matches:
            title = note.title.strip() or "(Untitled)"
            snippet = note.body.replace("\n", " ").strip()[:42]
            if note.mode == "checklist":
                items = note.normalized_items()
                done = sum(1 for it in items if it.done)
                snippet = f"{done}/{len(items)} items"
            label = f"{title}  ·  {snippet}" if snippet else title
            item = QListWidgetItem(label)
            icon = "pin_filled" if note.pinned else "checklist" if note.mode == "checklist" else "pages"
            item.setIcon(make_icon(icon, self._accent_hex(), 18))
            if note.reminder_at:
                item.setText(f"{label}  ·  Reminder")
            item.setToolTip(item.text())
            item.setData(Qt.ItemDataRole.UserRole, note.id)
            self._notes_list.addItem(item)

    def _on_list_item_clicked(self, item: QListWidgetItem) -> None:
        nid = item.data(Qt.ItemDataRole.UserRole)
        if nid:
            self._open_note(str(nid))

    def _show_list(self) -> None:
        self._active_note_id = None
        self._refresh_list()
        if self._stack and self._list_page:
            self._stack.setCurrentWidget(self._list_page)

    def _open_note(self, note_id: str) -> None:
        note = self._get_note(note_id)
        if note is None or self._expanded is None:
            return
        self._active_note_id = note.id
        self._syncing_editor = True
        try:
            self._title_edit.setText(note.title)
            if note.mode == "checklist":
                self._rebuild_checklist(note)
                self._body_stack.setCurrentIndex(1)
            else:
                self._text_edit.setPlainText(note.body)
                self._body_stack.setCurrentIndex(0)
        finally:
            self._syncing_editor = False
        self._sync_icons()
        if self._stack and self._editor_page:
            self._stack.setCurrentWidget(self._editor_page)

    def _rebuild_checklist(self, note: StickyNote) -> None:
        if self._check_layout is None:
            return
        while self._check_layout.count() > 1:
            it = self._check_layout.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        for idx, chk_item in enumerate(note.normalized_items()):
            row = QWidget()
            rlay = QHBoxLayout(row)
            rlay.setContentsMargins(2, 1, 2, 1)
            rlay.setSpacing(4)
            cb = QCheckBox(chk_item.text)
            cb.setChecked(chk_item.done)
            cb.setFont(_unicode_note_font(12))
            cb.toggled.connect(lambda state, i=idx: self._toggle_check_item(i, state))
            del_b = QPushButton("x")
            del_b.setFixedSize(18, 18)
            del_b.clicked.connect(lambda _=False, i=idx: self._delete_check_item(i))
            rlay.addWidget(cb, 1)
            rlay.addWidget(del_b)
            self._check_layout.insertWidget(self._check_layout.count() - 1, row)

    def _toggle_check_item(self, idx: int, state: bool) -> None:
        note = self._get_note(self._active_note_id)
        if note and 0 <= idx < len(note.items):
            note.items[idx]["done"] = state
            note.updated_at = time.time()
            self._sync_floating(note)
            self._schedule_save()

    def _delete_check_item(self, idx: int) -> None:
        note = self._get_note(self._active_note_id)
        if note and 0 <= idx < len(note.items):
            note.items.pop(idx)
            note.updated_at = time.time()
            self._rebuild_checklist(note)
            self._sync_floating(note)
            self._schedule_save()

    def _add_checklist_item(self) -> None:
        note = self._get_note(self._active_note_id)
        if note is None or self._check_add_edit is None:
            return
        txt = self._check_add_edit.text().strip()
        if not txt:
            return
        note.items.append({"text": txt[:500], "done": False})
        note.updated_at = time.time()
        self._check_add_edit.clear()
        self._rebuild_checklist(note)
        self._sync_floating(note)
        self._schedule_save()

    def _on_editor_changed(self) -> None:
        if self._syncing_editor:
            return
        note = self._get_note(self._active_note_id)
        if note is None:
            return
        note.title = self._title_edit.text()[:200]
        if note.mode == "text":
            note.body = self._text_edit.toPlainText()[:MAX_NOTE_CHARS]
        note.updated_at = time.time()
        self._sync_floating(note)
        self._schedule_save()

    def _toggle_mode(self) -> None:
        note = self._get_note(self._active_note_id)
        if note is None:
            return
        if note.mode == "text":
            items = []
            for line in note.body.splitlines():
                s = line.strip()
                if s.startswith(("[x]", "[X]", "- [x]", "- [X]")):
                    t = s.split("]", 1)[1].strip()
                    if t:
                        items.append({"text": t, "done": True})
                elif s.startswith(("[ ]", "- [ ]")):
                    t = s.split("]", 1)[1].strip()
                    if t:
                        items.append({"text": t, "done": False})
                elif s:
                    items.append({"text": s, "done": False})
            note.items = items
            note.mode = "checklist"
        else:
            note.body = "\n".join(
                f"- [{'x' if it.done else ' '}] {it.text}" for it in note.normalized_items()
            )
            note.mode = "text"
        note.updated_at = time.time()
        self._sync_floating(note)
        self._schedule_save()
        self._open_note(note.id)

    def _toggle_pin_note(self) -> None:
        note = self._get_note(self._active_note_id)
        if note:
            note.pinned = not note.pinned
            note.updated_at = time.time()
            self._sync_icons()
            self._refresh_list()
            self._schedule_save()

    def _cycle_color(self) -> None:
        note = self._get_note(self._active_note_id)
        if not note:
            return
        pal = self._palette()
        names = [n for n, _ in pal]
        cur = names.index(note.color_name) if note.color_name in names else -1
        note.color_name = names[(cur + 1) % len(names)]
        note.updated_at = time.time()
        self._sync_floating(note)
        self._schedule_save()

    def _delete_active_note(self) -> None:
        note = self._get_note(self._active_note_id)
        if note is None:
            return
        fw = self._floating_windows.pop(note.id, None)
        if fw is not None:
            fw.close()
            fw.deleteLater()
        if note in self._notes:
            self._notes.remove(note)
        self._schedule_save()
        self._reschedule_reminder()
        self._show_list()

    def _toggle_floating_active(self) -> None:
        note = self._get_note(self._active_note_id)
        if note is None:
            return
        note.floating = not note.floating
        if note.floating:
            self._spawn_floating_window(note)
        else:
            fw = self._floating_windows.pop(note.id, None)
            if fw is not None:
                fw.close()
                fw.deleteLater()
        self._sync_icons()
        self._schedule_save()

    def _restore_floating_windows(self) -> None:
        for note in self._notes:
            if note.floating:
                self._spawn_floating_window(note)

    def _spawn_floating_window(self, note: StickyNote) -> None:
        if note.id in self._floating_windows:
            fw = self._floating_windows[note.id]
            fw.sync_from_note(note, self._resolve_color_hex(note.color_name))
            if not self._fullscreen_hidden:
                fw.show()
            return
        fw = FloatingStickyWindow(
            note,
            self._resolve_color_hex(note.color_name),
            self._on_floating_geom_saved,
        )
        fw.changed.connect(self._on_floating_edited)
        fw.closed_floating.connect(self._on_floating_closed)
        self._floating_windows[note.id] = fw
        if not self._fullscreen_hidden:
            fw.show()

    def _sync_floating(self, note: StickyNote) -> None:
        fw = self._floating_windows.get(note.id)
        if fw is not None:
            fw.sync_from_note(note, self._resolve_color_hex(note.color_name))

    def _on_floating_edited(self, note_id: str) -> None:
        note = self._get_note(note_id)
        fw = self._floating_windows.get(note_id)
        if note and fw:
            fw.read_edits(note)
            if self._active_note_id == note_id and self._expanded is not None:
                self._open_note(note_id)
            self._refresh_list()
            self._schedule_save()

    def _on_floating_closed(self, note_id: str) -> None:
        note = self._get_note(note_id)
        if note:
            note.floating = False
        fw = self._floating_windows.pop(note_id, None)
        if fw is not None:
            fw.close()
            fw.deleteLater()
        self._sync_icons()
        self._schedule_save()

    def _on_floating_geom_saved(self, note_id: str, geom: list[int]) -> None:
        note = self._get_note(note_id)
        if note:
            note.float_geom = geom
            self._schedule_save()

    def _on_fullscreen_hidden(self, _event: str, hidden: Any) -> None:
        self._fullscreen_hidden = bool(hidden)
        for fw in self._floating_windows.values():
            if self._fullscreen_hidden:
                fw.hide()
            else:
                fw.show()

    def _show_reminder_menu(self, anchor: QPushButton) -> None:
        note = self._get_note(self._active_note_id)
        if note is None:
            return
        menu = QMenu(anchor)
        now = time.time()
        a10 = menu.addAction("In 10 minutes")
        a10.triggered.connect(lambda: self._set_reminder(note.id, now + 600))
        a60 = menu.addAction("In 1 hour")
        a60.triggered.connect(lambda: self._set_reminder(note.id, now + 3600))

        tom = (datetime.now() + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
        atom = menu.addAction("Tomorrow 9:00 AM")
        atom.triggered.connect(lambda: self._set_reminder(note.id, tom.timestamp()))

        acust = menu.addAction("Custom minutes...")
        acust.triggered.connect(lambda: self._prompt_custom_reminder(note.id))

        if note.reminder_at:
            menu.addSeparator()
            aclr = menu.addAction("Clear reminder")
            aclr.triggered.connect(lambda: self._set_reminder(note.id, None))
        menu.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))

    def _prompt_custom_reminder(self, note_id: str) -> None:
        mins, ok = QInputDialog.getInt(self._expanded, "Custom Reminder", "Minutes from now:", 15, 1, 10080)
        if ok:
            self._set_reminder(note_id, time.time() + mins * 60.0)

    def _set_reminder(self, note_id: str, epoch_sec: Optional[float]) -> None:
        note = self._get_note(note_id)
        if note is None:
            return
        note.reminder_at = epoch_sec
        note.updated_at = time.time()
        self._reschedule_reminder()
        self._sync_icons()
        self._schedule_save()

    def _reschedule_reminder(self) -> None:
        self._reminder_timer.stop()
        upcoming = [n.reminder_at for n in self._notes if n.reminder_at is not None]
        if not upcoming:
            return
        earliest = min(upcoming)
        delay_ms = max(200, int((earliest - time.time()) * 1000))
        # QTimer singleShot cap at ~24 days
        delay_ms = min(delay_ms, 2_000_000_000)
        self._reminder_timer.start(delay_ms)

    def _on_reminder_due(self) -> None:
        now = time.time()
        for note in self._notes:
            if note.reminder_at is not None and note.reminder_at <= now + 0.5:
                note.reminder_at = None
                self._fire_reminder(note)
        self._schedule_save()
        self._reschedule_reminder()

    def _fire_reminder(self, note: StickyNote) -> None:
        if not self.ctx:
            return
        title = note.title.strip() or "Note Reminder"
        snippet = note.body.replace("\n", " ").strip()[:48]
        aid = f"note_rem_{note.id}"

        def make_banner() -> QWidget:
            box = QWidget()
            lay = QHBoxLayout(box)
            lay.setContentsMargins(4, 0, 4, 0)
            lay.setSpacing(6)
            lbl = QLabel(title[:28])
            snooze_b = QPushButton("+10m")
            snooze_b.setFixedHeight(22)
            snooze_b.clicked.connect(lambda: self._snooze_reminder(note.id, aid))
            done_b = QPushButton("Done")
            done_b.setFixedHeight(22)
            done_b.clicked.connect(lambda: self.ctx.activity_manager.remove(aid) if self.ctx else None)
            lay.addWidget(lbl, 1)
            lay.addWidget(snooze_b)
            lay.addWidget(done_b)
            return box

        self.ctx.activity_manager.push(
            Activity(
                id=aid,
                source=self.id,
                priority=92,
                title=title,
                subtitle=snippet,
                widget_factory=make_banner,
                duration_ms=15000,
            )
        )
        self.ctx.event_bus.emit("tray_notify", (f"Reminder: {title}", snippet or "Edge Island Sticky Note"))

    def _snooze_reminder(self, note_id: str, activity_id: str) -> None:
        if self.ctx:
            self.ctx.activity_manager.remove(activity_id)
        self._set_reminder(note_id, time.time() + 600)

    def _on_quick_note(self, _event: str, _data: Any) -> None:
        if not self.ctx or self.ctx.island_window is None:
            return
        win = self.ctx.island_window
        if hasattr(win, "show_module_page"):
            win.show_module_page(self.id)
        self.create_note(open_editor=True)
        if hasattr(win, "activate_for_input"):
            win.activate_for_input()
        if self._text_edit is not None:
            self._text_edit.setFocus()

    def _show_more_menu(self, anchor: QPushButton) -> None:
        menu = QMenu(anchor)
        p_act = menu.addAction("Paste Clipboard as Note (Ctrl+Shift+V)")
        p_act.triggered.connect(self.paste_clipboard_as_note)
        menu.addSeparator()
        md_act = menu.addAction("Export All Notes to Markdown...")
        md_act.triggered.connect(self._prompt_export_markdown)
        bk_act = menu.addAction("Backup Notes JSON...")
        bk_act.triggered.connect(self._prompt_backup_json)
        rs_act = menu.addAction("Restore Notes JSON...")
        rs_act.triggered.connect(self._prompt_restore_json)
        menu.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))

    def export_markdown(self, dest: Path) -> None:
        lines: list[str] = []
        for note in self._notes:
            title = note.title.strip() or "Untitled"
            lines.append(f"# {title}")
            lines.append("")
            if note.mode == "checklist":
                for it in note.normalized_items():
                    lines.append(f"- [{'x' if it.done else ' '}] {it.text}")
            else:
                lines.append(note.body)
            lines.append("")
        dest.write_text("\n".join(lines), encoding="utf-8")

    def backup_json(self, dest: Path) -> None:
        payload = [asdict(n) for n in self._notes[:MAX_NOTES]]
        dest.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    def restore_json(self, src: Path) -> int:
        raw = json.loads(src.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            raise ValueError("Backup JSON must contain a list of notes")
        self._notes = self._parse_note_list(raw)
        self._flush_save()
        self._reschedule_reminder()
        self._refresh_list()
        self._restore_floating_windows()
        return len(self._notes)

    def _prompt_export_markdown(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self._expanded, "Export Notes Markdown", "edge_island_notes.md", "Markdown (*.md)")
        if path:
            self.export_markdown(Path(path))

    def _prompt_backup_json(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self._expanded, "Backup Notes JSON", "notes_backup.json", "JSON (*.json)")
        if path:
            self.backup_json(Path(path))

    def _prompt_restore_json(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self._expanded, "Restore Notes JSON", "", "JSON (*.json)")
        if path:
            try:
                self.restore_json(Path(path))
            except Exception as exc:
                log.debug("Could not restore the notes and their windows", exc_info=True)
                QMessageBox.warning(self._expanded, "Restore Failed", str(exc))
