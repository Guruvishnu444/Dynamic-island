"""Windows UserNotificationListener mirroring module (opt-in, off by default)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import threading
from typing import Optional

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from edge_island.core.activity_manager import Activity
from edge_island.core.logger import get_logger
from edge_island.core.module_base import IslandModule, ModuleContext
from edge_island.ui.widgets.scroll import configure_list_scrolling

log = get_logger("modules.notifications")


@dataclass
class MirroredNotification:
    uid: int
    app_name: str
    title: str
    body: str


class _NotifSignals(QObject):
    arrived = Signal(object)
    removed = Signal(int)
    status_changed = Signal(str)


class NotificationsModule(IslandModule):
    id = "notifications"
    name = "Notifications"
    description = "Mirrors Windows toast notifications via UserNotificationListener."
    priority = 88
    default_enabled = False

    def __init__(self) -> None:
        super().__init__()
        self._signals = _NotifSignals()
        self._signals.arrived.connect(self._on_notif_arrived)
        self._signals.removed.connect(self._on_notif_removed)
        self._signals.status_changed.connect(self._on_status_changed)

        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._stop_event: Optional[asyncio.Event] = None
        self._listener = None
        self._token = None
        self._seen_ids: set[int] = set()
        self._items: list[MirroredNotification] = []
        self._status_text: str = "Initializing..."
        self._expanded: Optional[QWidget] = None
        self._status_lbl: Optional[QLabel] = None
        self._list: Optional[QListWidget] = None

    def status_reason(self) -> str:
        return self._status_text

    def start(self, ctx: ModuleContext) -> None:
        self.ctx = ctx
        self._thread = threading.Thread(
            target=self._run_worker,
            name="EdgeIsland-Notifications",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        if self.ctx:
            self.ctx.activity_manager.clear_source(self.id)
        if self._loop and self._stop_event:
            try:
                self._loop.call_soon_threadsafe(self._stop_event.set)
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None

    def expanded_view(self) -> Optional[QWidget]:
        if self._expanded is None:
            w = QWidget()
            root = QVBoxLayout(w)
            root.setContentsMargins(2, 2, 2, 2)
            root.setSpacing(6)

            top = QHBoxLayout()
            self._status_lbl = QLabel(self._status_text)
            self._status_lbl.setProperty("muted", True)
            clr_btn = QPushButton("Clear")
            clr_btn.setFixedHeight(22)
            clr_btn.clicked.connect(self._clear_all)
            top.addWidget(self._status_lbl, 1)
            top.addWidget(clr_btn)
            root.addLayout(top)

            self._list = QListWidget()
            configure_list_scrolling(self._list)
            self._list.setFrameShape(QListWidget.Shape.NoFrame)
            root.addWidget(self._list, 1)
            self._expanded = w
        self._refresh_list()
        return self._expanded

    def _run_worker(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._stop_event = asyncio.Event()
        try:
            loop.run_until_complete(self._async_main())
        except Exception:
            log.exception("Notification listener loop crashed")
        finally:
            loop.close()
            self._loop = None

    async def _async_main(self) -> None:
        try:
            from winrt.windows.ui.notifications import (
                KnownNotificationBindings,
                NotificationKinds,
                UserNotificationChangedKind,
            )
            from winrt.windows.ui.notifications.management import (
                UserNotificationListener,
                UserNotificationListenerAccessStatus,
            )

            listener = UserNotificationListener.current
            status = await listener.request_access_async()
        except ImportError as exc:
            msg = f"Disabled: WinRT notifications blocked ({exc})"
            log.info("Notifications module disabled: %s", exc)
            self._signals.status_changed.emit(msg)
            return
        except Exception as exc:
            msg = f"Disabled: unavailable to unpackaged app ({exc})"
            log.info("UserNotificationListener unavailable: %s", exc)
            self._signals.status_changed.emit(msg)
            return

        if status != UserNotificationListenerAccessStatus.ALLOWED:
            name = UserNotificationListenerAccessStatus(status).name
            msg = f"Notification access {name} (Windows Settings -> Notifications)"
            log.warning(msg)
            self._signals.status_changed.emit(msg)
            return

        self._listener = listener
        self._signals.status_changed.emit("Listening for Windows toast notifications")

        # Seed existing IDs without spamming HUD for old notifications
        try:
            existing = await listener.get_notifications_async(NotificationKinds.TOAST)
            for n in existing:
                self._seen_ids.add(int(n.id))
        except Exception:
            pass

        loop = asyncio.get_running_loop()

        def _on_changed(_sender, args) -> None:
            uid = int(args.user_notification_id)
            if args.change_kind == UserNotificationChangedKind.REMOVED:
                loop.call_soon_threadsafe(lambda: self._signals.removed.emit(uid))
                return
            try:
                notif = listener.get_notification(uid)
            except Exception:
                return
            if notif is None:
                return
            app_name = (
                notif.app_info.display_info.display_name
                if notif.app_info and notif.app_info.display_info
                else "App"
            )
            binding = (
                notif.notification.visual.get_binding(KnownNotificationBindings.toast_generic)
                if notif.notification and notif.notification.visual
                else None
            )
            texts = [t.text for t in binding.get_text_elements() if t.text] if binding else []
            title = texts[0] if texts else app_name
            body = " — ".join(texts[1:]) if len(texts) > 1 else ""
            item = MirroredNotification(uid=uid, app_name=app_name, title=title, body=body)
            loop.call_soon_threadsafe(lambda: self._signals.arrived.emit(item))

        try:
            self._token = listener.add_notification_changed(_on_changed)
            assert self._stop_event is not None
            await self._stop_event.wait()
        except OSError as exc:
            # Unpackaged Win32 apps often receive ERROR_NOT_FOUND (-2147023728) on push event registration;
            # fall back to lightweight async toast polling.
            log.info("Notification push event unavailable (%s); using 3s async toast fallback", exc)
            self._signals.status_changed.emit("Listening (3s toast sync fallback for unpackaged app)")
            assert self._stop_event is not None
            while not self._stop_event.is_set():
                try:
                    current = await listener.get_notifications_async(NotificationKinds.TOAST)
                    current_ids = set()
                    for notif in current:
                        uid = int(notif.id)
                        current_ids.add(uid)
                        if uid not in self._seen_ids:
                            app_name = (
                                notif.app_info.display_info.display_name
                                if notif.app_info and notif.app_info.display_info
                                else "App"
                            )
                            binding = (
                                notif.notification.visual.get_binding(KnownNotificationBindings.toast_generic)
                                if notif.notification and notif.notification.visual
                                else None
                            )
                            texts = [t.text for t in binding.get_text_elements() if t.text] if binding else []
                            title = texts[0] if texts else app_name
                            body = " — ".join(texts[1:]) if len(texts) > 1 else ""
                            item = MirroredNotification(uid=uid, app_name=app_name, title=title, body=body)
                            self._signals.arrived.emit(item)
                    # Prune removed
                    for existing_item in list(self._items):
                        if existing_item.uid not in current_ids:
                            self._signals.removed.emit(existing_item.uid)
                except Exception:
                    log.debug("Toast fallback poll error", exc_info=True)
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=3.0)
                except asyncio.TimeoutError:
                    pass

        if self._token is not None:
            try:
                listener.remove_notification_changed(self._token)
            except Exception:
                pass
            self._token = None

    def _on_status_changed(self, text: str) -> None:
        self._status_text = text
        if self._status_lbl:
            self._status_lbl.setText(text)

    def _on_notif_arrived(self, item: MirroredNotification) -> None:
        if item.uid in self._seen_ids:
            return
        self._seen_ids.add(item.uid)
        self._items.insert(0, item)
        self._items = self._items[:30]
        self._refresh_list()

        if self.ctx:
            dur = int(self.ctx.config.get("activities", "notification_duration_ms", default=4000))
            self.ctx.activity_manager.push(
                Activity(
                    id=f"notif_{item.uid}",
                    source=self.id,
                    priority=self.priority,
                    title=f"{item.app_name}: {item.title}",
                    subtitle=item.body[:60],
                    duration_ms=dur,
                )
            )

    def _on_notif_removed(self, uid: int) -> None:
        self._items = [n for n in self._items if n.uid != uid]
        self._refresh_list()

    def _clear_all(self) -> None:
        self._items.clear()
        self._refresh_list()

    def _refresh_list(self) -> None:
        if self._list is None:
            return
        self._list.clear()
        if not self._items:
            empty = QListWidgetItem("No mirrored notifications yet.")
            self._list.addItem(empty)
            return
        for n in self._items:
            txt = f"[{n.app_name}] {n.title}"
            if n.body:
                txt += f"\n{n.body[:100]}"
            it = QListWidgetItem(txt)
            self._list.addItem(it)
