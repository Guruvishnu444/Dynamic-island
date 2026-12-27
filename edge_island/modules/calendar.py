"""Offline calendar with local events and one-shot reminders."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from pathlib import Path
import time
import uuid
from typing import Any

from PySide6.QtCore import QDate, QLocale, QTime, QTimer, Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from edge_island.core.activity_manager import Activity
from edge_island.core.logger import get_logger
from edge_island.core.module_base import IslandModule, ModuleContext
from edge_island.core.persistence import atomic_write_text
from edge_island.core.theme import DEFAULT_THEME, contrast_text_for, qt_css_color
from edge_island.ui.widgets.icons import make_icon

log = get_logger("modules.calendar")

MAX_EVENTS = 2_000
MAX_EVENTS_FILE_BYTES = 1_000_000
REMINDER_OPTIONS = (0, 5, 15, 60, 1440)


class CalendarModule(IslandModule):
    id = "calendar"
    name = "Calendar"
    description = "Browse dates, save local events, and get reminders. Works offline."
    priority = 68
    default_enabled = True

    def __init__(self) -> None:
        super().__init__()
        self._locale = QLocale.system()
        self._today = QDate.currentDate()
        self._selected_date = self._today
        self._visible_month = QDate(self._today.year(), self._today.month(), 1)
        self._grid_start = QDate(self._today.year(), self._today.month(), 1)
        self._events: list[dict[str, Any]] = []
        self._events_file: Path | None = None
        self._reminder_timer = QTimer()
        self._reminder_timer.setSingleShot(True)
        self._reminder_timer.timeout.connect(self._on_reminder_due)

        self._expanded: QWidget | None = None
        self._month_label: QLabel | None = None
        self._selected_label: QLabel | None = None
        self._events_button: QPushButton | None = None
        self._day_buttons: list[QPushButton] = []

    def start(self, ctx: ModuleContext) -> None:
        self.ctx = ctx
        self._events_file = (ctx.data_dir or ctx.app_dir) / "calendar_events.json"
        self._load_events()
        ctx.event_bus.subscribe("theme_reloaded", self._on_theme_reloaded)
        self._reschedule_reminder()

    def stop(self) -> None:
        self._reminder_timer.stop()
        if self.ctx:
            self.ctx.event_bus.unsubscribe("theme_reloaded", self._on_theme_reloaded)
            self.ctx.activity_manager.clear_source(self.id)
        self._expanded = None
        self._month_label = None
        self._selected_label = None
        self._events_button = None
        self._day_buttons.clear()

    def expanded_view(self) -> QWidget:
        if self._expanded is None:
            root_widget = QWidget()
            panel = QHBoxLayout(root_widget)
            panel.setContentsMargins(2, 0, 2, 0)
            panel.setSpacing(16)
            summary = QVBoxLayout()
            summary.setSpacing(2)
            summary.addStretch()
            self._day_number = QLabel()
            self._day_number.setObjectName("DateNumber")
            self._day_number.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._day_number.setFixedHeight(48)
            self._selected_label = QLabel()
            self._selected_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._selected_label.setProperty("muted", True)
            summary.addWidget(self._day_number)
            summary.addWidget(self._selected_label)
            panel.addLayout(summary)
            root = QVBoxLayout()
            root.setSpacing(2)
            panel.addLayout(root, 1)

            header = QHBoxLayout()
            header.setSpacing(4)
            self._previous = self._month_button("Previous month", -1)
            self._month_label = QLabel()
            self._month_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._month_label.setObjectName("PageAccent")
            self._next = self._month_button("Next month", 1)
            header.addWidget(self._previous)
            header.addWidget(self._month_label, 1)
            header.addWidget(self._next)
            root.addLayout(header)

            weekdays = QGridLayout()
            weekdays.setContentsMargins(0, 0, 0, 0)
            weekdays.setHorizontalSpacing(2)
            weekdays.setVerticalSpacing(0)
            for column in range(7):
                weekday_number = (self._first_weekday() + column - 1) % 7 + 1
                weekday = QLabel(self._locale.dayName(weekday_number, QLocale.FormatType.ShortFormat))
                weekday.setAlignment(Qt.AlignmentFlag.AlignCenter)
                weekday.setProperty("muted", True)
                weekday.setFixedHeight(14)
                weekdays.addWidget(weekday, 0, column)
            root.addLayout(weekdays)

            days = QGridLayout()
            days.setContentsMargins(0, 0, 0, 0)
            days.setHorizontalSpacing(2)
            days.setVerticalSpacing(1)
            for index in range(42):
                button = QPushButton()
                button.setMinimumHeight(17)
                button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
                button.clicked.connect(lambda _checked=False, cell=index: self._select_cell(cell))
                self._day_buttons.append(button)
                days.addWidget(button, index // 7, index % 7)
            root.addLayout(days, 1)

            self._events_button = QPushButton()
            self._events_button.setProperty("subtle", True)
            self._events_button.clicked.connect(self._open_event_manager)
            add_button = QPushButton("+  Add event")
            add_button.setToolTip("Add an event for this date")
            add_button.setProperty("primary", True)
            add_button.clicked.connect(lambda _checked=False: self._add_event())
            today_button = QPushButton("Today")
            today_button.setProperty("subtle", True)
            today_button.clicked.connect(lambda _checked=False: self._go_to_today())
            for action in (self._events_button, today_button, add_button):
                action.setProperty("small", True)
                action.setFixedSize(102, 24)
                action.setCursor(Qt.CursorShape.PointingHandCursor)
                summary.addWidget(action)
            summary.addStretch()

            self._expanded = root_widget

        self._render()
        return self._expanded

    def _first_weekday(self) -> int:
        weekday = self._locale.firstDayOfWeek()
        return int(getattr(weekday, "value", weekday))

    def _month_button(self, label: str, delta: int) -> QPushButton:
        button = QPushButton()
        button.setFixedSize(28, 20)
        button.setAccessibleName(label)
        button.setToolTip(label)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setStyleSheet("QPushButton { padding: 0; border-radius: 7px; }")
        button.clicked.connect(lambda _checked=False: self._change_month(delta))
        return button

    def _change_month(self, delta: int) -> None:
        self._visible_month = self._visible_month.addMonths(delta)
        day = min(self._selected_date.day(), self._visible_month.daysInMonth())
        self._selected_date = QDate(self._visible_month.year(), self._visible_month.month(), day)
        self._render()

    def _select_cell(self, cell: int) -> None:
        self._selected_date = self._grid_start.addDays(cell)
        if (
            self._selected_date.month() != self._visible_month.month()
            or self._selected_date.year() != self._visible_month.year()
        ):
            self._visible_month = QDate(self._selected_date.year(), self._selected_date.month(), 1)
        self._render()

    def _go_to_today(self) -> None:
        self._today = QDate.currentDate()
        self._selected_date = self._today
        self._visible_month = QDate(self._today.year(), self._today.month(), 1)
        self._render()

    def _render(self) -> None:
        if self._month_label is None or self._selected_label is None:
            return
        self._today = QDate.currentDate()
        self._month_label.setText(self._locale.toString(self._visible_month, "MMMM yyyy"))
        palette = self.ctx.theme.page_data(self.id) if self.ctx else DEFAULT_THEME
        self._previous.setIcon(make_icon("chevron_left", palette["accent"]))
        self._next.setIcon(make_icon("chevron_right", palette["accent"]))
        full_date = self._locale.toString(self._selected_date, QLocale.FormatType.LongFormat)
        self._day_number.setText(str(self._selected_date.day()))
        self._selected_label.setText(self._locale.toString(self._selected_date, "dddd"))
        self._selected_label.setToolTip(full_date)
        if self._events_button:
            count = len(self._events_for_date(self._selected_date))
            self._events_button.setText("1 event" if count == 1 else f"{count} events")
            self._events_button.setToolTip(f"View events for {full_date}")

        first_day = QDate(self._visible_month.year(), self._visible_month.month(), 1)
        offset = (first_day.dayOfWeek() - self._first_weekday()) % 7
        self._grid_start = first_day.addDays(-offset)
        for index, button in enumerate(self._day_buttons):
            date = self._grid_start.addDays(index)
            in_month = date.month() == self._visible_month.month() and date.year() == self._visible_month.year()
            events = self._events_for_date(date)
            marker = " •" if events else ""
            button.setText(f"{date.day()}{marker}")
            tooltip = self._locale.toString(date, QLocale.FormatType.LongFormat)
            if events:
                detail = "\n".join(f"{event['time']}  {event['title']}" for event in events[:5])
                more = f"\n+ {len(events) - 5} more" if len(events) > 5 else ""
                tooltip += f"\n{len(events)} event(s)\n{detail}{more}"
            button.setToolTip(tooltip)
            style = self._day_button_style(date, in_month, bool(events), palette)
            if style != button.styleSheet():
                button.setStyleSheet(style)

    def _day_button_style(self, date: QDate, in_month: bool, has_events: bool, data: dict[str, Any]) -> str:
        surface = qt_css_color(str(data.get("surface", DEFAULT_THEME["surface"])))
        text = qt_css_color(str(data.get("text_primary", DEFAULT_THEME["text_primary"])))
        muted = qt_css_color(str(data.get("text_secondary", DEFAULT_THEME["text_secondary"])))
        accent = qt_css_color(str(data.get("accent", DEFAULT_THEME["accent"])))
        selected = date == self._selected_date
        fill = accent if selected else "transparent"
        foreground = text if in_month else muted
        if selected:
            foreground = contrast_text_for(str(data.get("accent", DEFAULT_THEME["accent"])))
        elif has_events:
            foreground = accent
        border = accent if date == self._today else "transparent"
        weight = 600 if selected or has_events or date == self._today else 400
        return (
            "QPushButton {"
            f"background-color: {fill}; color: {foreground}; border: 1px solid {border}; "
            f"border-radius: 6px; padding: 0; font-size: 12px; font-weight: {weight};"
            "} QPushButton:hover {"
            f"background-color: {fill if selected else surface}; border-color: {accent};"
            "}"
        )

    def _events_for_date(self, date: QDate) -> list[dict[str, Any]]:
        key = date.toString("yyyy-MM-dd")
        return sorted(
            (event for event in self._events if event["date"] == key),
            key=lambda event: event["time"],
        )

    def _load_events(self) -> None:
        self._events = []
        path = self._events_file
        if path is None or not path.exists():
            return
        try:
            if path.stat().st_size > MAX_EVENTS_FILE_BYTES:
                raise ValueError("calendar events file exceeds the size limit")
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or raw.get("version") != 1 or not isinstance(raw.get("events"), list):
                raise ValueError("calendar events file has an invalid format")
            parsed: list[dict[str, Any]] = []
            seen: set[str] = set()
            for entry in raw["events"][:MAX_EVENTS]:
                event = self._validate_event(entry)
                if event is not None and event["id"] not in seen:
                    parsed.append(event)
                    seen.add(event["id"])
            self._events = parsed
        except (OSError, ValueError, TypeError, RecursionError) as exc:
            stamp = int(time.time())
            corrupt = path.with_name(f"calendar_events.corrupt.{stamp}.json")
            try:
                os.replace(path, corrupt)
            except OSError:
                pass
            log.warning("Invalid calendar events file moved aside (%s)", type(exc).__name__)
            self._events = []

    @staticmethod
    def _validate_event(raw: Any) -> dict[str, Any] | None:
        if not isinstance(raw, dict):
            return None
        raw_title = raw.get("title")
        if not isinstance(raw_title, str):
            return None
        title = " ".join(raw_title.split())[:160]
        if not title:
            return None
        date_text = str(raw.get("date", ""))
        time_text = str(raw.get("time", ""))
        try:
            date_text = datetime.strptime(date_text, "%Y-%m-%d").strftime("%Y-%m-%d")
            time_text = datetime.strptime(time_text, "%H:%M").strftime("%H:%M")
        except ValueError:
            return None
        reminder = raw.get("reminder_minutes")
        if isinstance(reminder, bool) or reminder not in REMINDER_OPTIONS:
            reminder = None
        event_id = str(raw.get("id", ""))
        try:
            event_id = str(uuid.UUID(event_id))
        except ValueError:
            event_id = str(uuid.uuid4())
        return {
            "id": event_id,
            "title": title,
            "date": date_text,
            "time": time_text,
            "reminder_minutes": reminder,
            "reminded": raw.get("reminded") is True,
        }

    def _save_events(self) -> bool:
        if self._events_file is None:
            return False
        payload = json.dumps({"version": 1, "events": self._events}, ensure_ascii=False, indent=2) + "\n"
        if len(payload.encode("utf-8")) > MAX_EVENTS_FILE_BYTES:
            log.warning("Calendar events were not saved because they exceed the size limit")
            return False
        try:
            atomic_write_text(self._events_file, payload)
            return True
        except OSError:
            log.warning("Could not save calendar events", exc_info=True)
            return False

    def _commit_events(self, updated: list[dict[str, Any]], parent: QWidget | None = None) -> bool:
        previous = self._events
        self._events = updated
        if not self._save_events():
            self._events = previous
            if parent is not None:
                QMessageBox.warning(parent, "Calendar", "Could not save the event to local storage.")
            return False
        self._render()
        self._reschedule_reminder()
        return True

    def _prompt_event(self, event: dict[str, Any] | None = None) -> dict[str, Any] | None:
        dialog = QDialog(self._expanded)
        dialog.setWindowTitle("Edit Event" if event else "Add Event")
        form = QFormLayout(dialog)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        title_edit = QLineEdit(str(event["title"]) if event else "")
        title_edit.setMaxLength(160)
        title_edit.setPlaceholderText("Event title")
        date_label = QLabel(self._locale.toString(self._selected_date, QLocale.FormatType.LongFormat))
        date_label.setProperty("muted", True)
        time_edit = QTimeEdit()
        time_edit.setDisplayFormat(self._locale.timeFormat(QLocale.FormatType.ShortFormat))
        time_edit.setTime(
            QTime.fromString(str(event["time"]), "HH:mm") if event else QTime(9, 0)
        )
        reminder_box = QComboBox()
        reminder_box.addItem("No reminder", None)
        for minutes, label in (
            (0, "At event time"),
            (5, "5 minutes before"),
            (15, "15 minutes before"),
            (60, "1 hour before"),
            (1440, "1 day before"),
        ):
            reminder_box.addItem(label, minutes)
        reminder_index = reminder_box.findData(event["reminder_minutes"] if event else None)
        reminder_box.setCurrentIndex(max(0, reminder_index))

        form.addRow("Title", title_edit)
        form.addRow("Date", date_label)
        form.addRow("Time", time_edit)
        form.addRow("Reminder", reminder_box)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=dialog,
        )
        save_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        if save_button:
            save_button.setText("Save")
        buttons.accepted.connect(
            lambda: dialog.accept()
            if title_edit.text().strip()
            else QMessageBox.warning(dialog, "Calendar", "Enter an event title.")
        )
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)

        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        date_text = self._selected_date.toString("yyyy-MM-dd")
        time_text = time_edit.time().toString("HH:mm")
        reminder_value = reminder_box.currentData()
        reminder_value = reminder_value if reminder_value in REMINDER_OPTIONS else None
        reminder_changed = bool(
            event
            and (
                event["date"] != date_text
                or event["time"] != time_text
                or event["reminder_minutes"] != reminder_value
            )
        )
        return {
            "id": event["id"] if event else str(uuid.uuid4()),
            "title": " ".join(title_edit.text().split())[:160],
            "date": date_text,
            "time": time_text,
            "reminder_minutes": reminder_value,
            "reminded": bool(event and event["reminded"] and not reminder_changed),
        }

    def _open_event_manager(self) -> None:
        dialog = QDialog(self._expanded)
        full_date = self._locale.toString(self._selected_date, QLocale.FormatType.LongFormat)
        dialog.setWindowTitle("Calendar Events")
        dialog.resize(380, 290)
        root = QVBoxLayout(dialog)
        heading = QLabel(full_date)
        heading.setObjectName("SectionTitle")
        root.addWidget(heading)

        event_list = QListWidget()
        root.addWidget(event_list, 1)

        row = QHBoxLayout()
        add_button = QPushButton("Add Event")
        edit_button = QPushButton("Edit")
        delete_button = QPushButton("Delete")
        delete_button.setProperty("destructive", True)
        close_button = QPushButton("Done")
        close_button.setProperty("primary", True)
        row.addWidget(add_button)
        row.addWidget(edit_button)
        row.addWidget(delete_button)
        row.addStretch(1)
        row.addWidget(close_button)
        root.addLayout(row)

        def refresh_list() -> None:
            event_list.clear()
            for item in self._events_for_date(self._selected_date):
                reminder = self._reminder_label(item["reminder_minutes"])
                suffix = f"  ·  {reminder}" if reminder else ""
                row_item = QListWidgetItem(f"{item['time']}  ·  {item['title']}{suffix}")
                row_item.setData(Qt.ItemDataRole.UserRole, item["id"])
                event_list.addItem(row_item)
            if event_list.count() == 0:
                event_list.addItem("No events for this date yet.")
            selected = bool(event_list.currentItem() and event_list.currentItem().data(Qt.ItemDataRole.UserRole))
            edit_button.setEnabled(selected)
            delete_button.setEnabled(selected)

        def selected_event() -> dict[str, Any] | None:
            item = event_list.currentItem()
            event_id = item.data(Qt.ItemDataRole.UserRole) if item else None
            return next((entry for entry in self._events if entry["id"] == event_id), None)

        def update_selection_state(_row: int = -1) -> None:
            selected = selected_event() is not None
            edit_button.setEnabled(selected)
            delete_button.setEnabled(selected)

        def add_event() -> None:
            if len(self._events) >= MAX_EVENTS:
                QMessageBox.warning(dialog, "Calendar", "The calendar has reached its event limit.")
                return
            entry = self._prompt_event()
            if entry and self._commit_events([*self._events, entry], dialog):
                refresh_list()

        def edit_event() -> None:
            current = selected_event()
            if current is None:
                return
            replacement = self._prompt_event(current)
            if replacement:
                updated = [replacement if entry["id"] == current["id"] else entry for entry in self._events]
                if self._commit_events(updated, dialog):
                    refresh_list()

        def delete_event() -> None:
            current = selected_event()
            if current is None:
                return
            answer = QMessageBox.question(
                dialog,
                "Delete Event",
                f"Delete ‘{current['title']}’?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer == QMessageBox.StandardButton.Yes:
                updated = [entry for entry in self._events if entry["id"] != current["id"]]
                if self._commit_events(updated, dialog):
                    refresh_list()

        event_list.currentRowChanged.connect(update_selection_state)
        add_button.clicked.connect(add_event)
        edit_button.clicked.connect(edit_event)
        delete_button.clicked.connect(delete_event)
        close_button.clicked.connect(dialog.accept)
        refresh_list()
        dialog.exec()

    def _add_event(self) -> None:
        if len(self._events) >= MAX_EVENTS:
            QMessageBox.warning(self._expanded, "Calendar", "The calendar has reached its event limit.")
            return
        entry = self._prompt_event()
        if entry:
            self._commit_events([*self._events, entry], self._expanded)

    @staticmethod
    def _reminder_label(minutes: int | None) -> str:
        if minutes is None:
            return ""
        if minutes == 0:
            return "at event time"
        if minutes == 1440:
            return "1 day before"
        if minutes == 60:
            return "1 hour before"
        return f"{minutes} minutes before"

    @staticmethod
    def _event_start(event: dict[str, Any]) -> datetime | None:
        try:
            return datetime.strptime(f"{event['date']} {event['time']}", "%Y-%m-%d %H:%M")
        except (KeyError, ValueError):
            return None

    def _reschedule_reminder(self) -> None:
        self._reminder_timer.stop()
        due_times = []
        for event in self._events:
            minutes = event["reminder_minutes"]
            start = self._event_start(event)
            if minutes is None or event["reminded"] or start is None:
                continue
            due_times.append(start - timedelta(minutes=minutes))
        if not due_times:
            return
        delay_ms = max(200, int((min(due_times) - datetime.now()).total_seconds() * 1000))
        self._reminder_timer.start(min(delay_ms, 2_000_000_000))

    def _on_reminder_due(self) -> None:
        now = datetime.now()
        changed = False
        for event in self._events:
            minutes = event["reminder_minutes"]
            start = self._event_start(event)
            if minutes is None or event["reminded"] or start is None:
                continue
            due = start - timedelta(minutes=minutes)
            if due <= now + timedelta(milliseconds=500):
                event["reminded"] = True
                changed = True
                if start >= now - timedelta(minutes=1):
                    self._fire_event_reminder(event)
        if changed:
            self._save_events()
            self._render()
        self._reschedule_reminder()

    def _fire_event_reminder(self, event: dict[str, Any]) -> None:
        if not self.ctx:
            return
        title = event["title"]
        event_date = QDate.fromString(event["date"], "yyyy-MM-dd")
        date_label = self._locale.toString(event_date, "ddd, MMM d")
        activity_id = f"calendar_reminder_{event['id']}"
        self.ctx.activity_manager.push(
            Activity(
                id=activity_id,
                source=self.id,
                priority=92,
                title=title,
                subtitle=f"{date_label} at {event['time']}",
                duration_ms=20_000,
            )
        )
        self.ctx.event_bus.emit("tray_notify", (f"Event reminder: {title}", f"{date_label} at {event['time']}"))

    def _on_theme_reloaded(self, _event: str, _data: Any) -> None:
        self._render()
