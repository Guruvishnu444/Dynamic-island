"""Plugin / module interface for Edge Island."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from PySide6.QtWidgets import QWidget

if TYPE_CHECKING:
    from edge_island.core.activity_manager import ActivityManager
    from edge_island.core.config import ConfigManager
    from edge_island.core.event_bus import EventBus
    from edge_island.core.theme import ThemeManager


@dataclass
class ModuleContext:
    """Shared services provided to every loaded module."""

    app_dir: Path
    config: ConfigManager
    theme: ThemeManager
    event_bus: EventBus
    activity_manager: ActivityManager
    island_window: Any = None
    data_dir: Optional[Path] = None


class IslandModule(ABC):
    """Base class for all Edge Island modules and drop-in plugins."""

    id: str = ""
    name: str = "Unnamed Module"
    description: str = ""
    priority: int = 50
    default_enabled: bool = True
    settings_schema: dict[str, Any] = {}

    def __init__(self) -> None:
        self.ctx: Optional[ModuleContext] = None
        self._started: bool = False

    @property
    def is_started(self) -> bool:
        return self._started

    def settings(self) -> dict[str, Any]:
        """Return this module's sub-dict under config.module_settings.<id>."""
        if not self.ctx:
            return {}
        val = self.ctx.config.get("module_settings", self.id, default={})
        return val if isinstance(val, dict) else {}

    def is_active(self) -> bool:
        """Whether this module currently has content to show in compact/page views."""
        return self._started

    @abstractmethod
    def start(self, ctx: ModuleContext) -> None:
        """Initialize resources and subscribe to events."""

    @abstractmethod
    def stop(self) -> None:
        """Release timers, threads, and native handles."""

    def compact_view(self) -> Optional[QWidget]:
        """Return a compact QWidget for the pill (lazy-created)."""
        return None

    def expanded_view(self) -> Optional[QWidget]:
        """Return an expanded QWidget for the island page (lazy-created)."""
        return None

    def on_event(self, event: str, data: Any) -> None:
        """Optional hook invoked when subscribed events or config updates occur."""
        return None
