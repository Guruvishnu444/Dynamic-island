"""Auto-discovery and lifecycle management for modules in modules/."""

from __future__ import annotations

import importlib.util
import inspect
from pathlib import Path
import sys
from typing import Optional

from edge_island.core.logger import get_logger
from edge_island.core.module_base import IslandModule, ModuleContext

log = get_logger("module_loader")


class ModuleLoader:
    """Discovers IslandModule subclasses in modules/ and manages start/stop/order."""

    def __init__(self, modules_dir: Path) -> None:
        self.modules_dir = modules_dir
        self.discovered: dict[str, type[IslandModule]] = {}
        self.instances: dict[str, IslandModule] = {}
        self._ctx: Optional[ModuleContext] = None

    def discover(self) -> dict[str, type[IslandModule]]:
        """Scan modules/*.py (ignoring _*.py) and register IslandModule subclasses."""
        self.discovered.clear()
        if not self.modules_dir.exists():
            return self.discovered

        for path in sorted(self.modules_dir.glob("*.py")):
            if path.name.startswith("_"):
                continue
            mod_name = f"edge_island.modules.{path.stem}"
            try:
                if mod_name in sys.modules:
                    module = sys.modules[mod_name]
                else:
                    spec = importlib.util.spec_from_file_location(mod_name, path)
                    if spec is None or spec.loader is None:
                        continue
                    module = importlib.util.module_from_spec(spec)
                    sys.modules[mod_name] = module
                    spec.loader.exec_module(module)

                for _, obj in inspect.getmembers(module, inspect.isclass):
                    if (
                        issubclass(obj, IslandModule)
                        and obj is not IslandModule
                        and not inspect.isabstract(obj)
                        and getattr(obj, "id", "")
                    ):
                        self.discovered[obj.id] = obj
                        log.debug("Discovered module '%s' (%s)", obj.id, path.name)
            except Exception:
                log.exception("Failed to import module file %s", path.name)

        return self.discovered

    def sync_with_config(self, ctx: ModuleContext) -> list[IslandModule]:
        """Start enabled modules, stop disabled ones, and return ordered active list."""
        self._ctx = ctx
        enabled_list = ctx.config.get("modules", "enabled", default=[])
        order_list = ctx.config.get("modules", "order", default=[])
        enabled_set = set(enabled_list) if isinstance(enabled_list, list) else set()

        # Also honor explicit per-module opt-in flag in module_settings.<id>.enabled if present
        for mod_id, cls in self.discovered.items():
            per_mod = ctx.config.get("module_settings", mod_id, default={})
            if isinstance(per_mod, dict) and "enabled" in per_mod:
                if per_mod["enabled"]:
                    enabled_set.add(mod_id)
                else:
                    enabled_set.discard(mod_id)

        # Stop modules that are no longer enabled
        for mod_id in list(self.instances.keys()):
            if mod_id not in enabled_set:
                self._stop_module(mod_id)

        # Start newly enabled modules
        for mod_id in enabled_set:
            if mod_id in self.discovered and mod_id not in self.instances:
                self._start_module(mod_id, ctx)

        # Notify running modules of config change
        for inst in self.instances.values():
            try:
                inst.on_event("config_reloaded", ctx.config.data)
            except Exception:
                log.exception("Module '%s' failed handling config_reloaded", inst.id)

        return self.ordered_modules(order_list)

    def ordered_modules(self, order_list: list[str] | None = None) -> list[IslandModule]:
        """Return running modules sorted by config order, then priority desc."""
        if order_list is None and self._ctx is not None:
            order_list = self._ctx.config.get("modules", "order", default=[])
        order_index = {m: idx for idx, m in enumerate(order_list or [])}
        return sorted(
            self.instances.values(),
            key=lambda m: (order_index.get(m.id, 10_000), -m.priority, m.id),
        )

    def get(self, mod_id: str) -> Optional[IslandModule]:
        return self.instances.get(mod_id)

    def stop_all(self) -> None:
        """Stop all active modules cleanly."""
        for mod_id in list(self.instances.keys()):
            self._stop_module(mod_id)

    def _start_module(self, mod_id: str, ctx: ModuleContext) -> None:
        cls = self.discovered[mod_id]
        try:
            inst = cls()
            inst.ctx = ctx
            inst.start(ctx)
            inst._started = True
            self.instances[mod_id] = inst
            log.info("Started module '%s'", mod_id)
        except Exception:
            log.exception("Failed to start module '%s'", mod_id)

    def _stop_module(self, mod_id: str) -> None:
        inst = self.instances.pop(mod_id, None)
        if inst is None:
            return
        try:
            inst.stop()
        except Exception:
            log.exception("Failed to stop module '%s'", mod_id)
        finally:
            inst._started = False
