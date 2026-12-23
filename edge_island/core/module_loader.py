"""Lazy discovery and isolated lifecycle management for modules/ plugins."""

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
    """Index module files without importing disabled modules; load on demand."""

    def __init__(self, modules_dir: Path) -> None:
        self.modules_dir = modules_dir
        self.discovered: dict[str, type[IslandModule]] = {}
        self.instances: dict[str, IslandModule] = {}
        self._module_paths: dict[str, Path] = {}
        self._loaded_paths: set[Path] = set()
        self._ctx: Optional[ModuleContext] = None

    @property
    def available_ids(self) -> set[str]:
        """Return filename IDs plus class IDs from modules already imported."""
        return set(self._module_paths) | set(self.discovered)

    def discover(self) -> dict[str, type[IslandModule]]:
        """Index module files. Imports are deferred until an ID is enabled."""
        self._module_paths.clear()
        if self.modules_dir.exists():
            self._module_paths = {
                path.stem: path
                for path in sorted(self.modules_dir.glob("*.py"))
                # Artwork helpers are imported by media and stats, not standalone pages.
                if not path.name.startswith("_") and path.stem != "media_art"
            }
        return self.discovered

    def _load_path(self, path: Path) -> None:
        if path in self._loaded_paths:
            return
        self._loaded_paths.add(path)
        mod_name = f"edge_island.modules.{path.stem}"
        module = sys.modules.get(mod_name)
        try:
            if module is None:
                spec = importlib.util.spec_from_file_location(mod_name, path)
                if spec is None or spec.loader is None:
                    return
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
                    log.debug("Loaded module definition '%s' (%s)", obj.id, path.name)
        except Exception:
            if sys.modules.get(mod_name) is module:
                sys.modules.pop(mod_name, None)
            log.exception("Failed to import module file %s", path.name)

    def _ensure_module_loaded(self, mod_id: str) -> None:
        if mod_id in self.discovered:
            return
        direct = self._module_paths.get(mod_id)
        if direct is not None:
            self._load_path(direct)
        if mod_id not in self.discovered:
            # Preserve third-party plugins whose class ID differs from filename.
            for path in self._module_paths.values():
                if path not in self._loaded_paths:
                    self._load_path(path)
                    if mod_id in self.discovered:
                        break

    def sync_with_config(self, ctx: ModuleContext) -> list[IslandModule]:
        """Start enabled modules, stop disabled ones, then notify active modules."""
        self._ctx = ctx
        enabled_list = ctx.config.get("modules", "enabled", default=[])
        order_list = ctx.config.get("modules", "order", default=[])
        enabled_set = {str(mid) for mid in enabled_list} if isinstance(enabled_list, list) else set()

        for mod_id in sorted(self.available_ids):
            per_mod = ctx.config.get("module_settings", mod_id, default={})
            if isinstance(per_mod, dict) and "enabled" in per_mod:
                if per_mod["enabled"]:
                    enabled_set.add(mod_id)
                else:
                    enabled_set.discard(mod_id)

        for mod_id in list(self.instances):
            if mod_id not in enabled_set:
                self._stop_module(mod_id)

        ordered_ids = [str(mid) for mid in order_list] if isinstance(order_list, list) else []
        start_ids = list(dict.fromkeys([*ordered_ids, *sorted(enabled_set)]))
        for mod_id in start_ids:
            if mod_id not in enabled_set or mod_id in self.instances:
                continue
            self._ensure_module_loaded(mod_id)
            if mod_id in self.discovered:
                self._start_module(mod_id, ctx)

        for inst in list(self.instances.values()):
            try:
                inst.on_event("config_reloaded", ctx.config.data)
            except Exception:
                log.exception("Module '%s' failed handling config_reloaded", inst.id)
        return self.ordered_modules(order_list)

    def ordered_modules(self, order_list: list[str] | None = None) -> list[IslandModule]:
        if order_list is None and self._ctx is not None:
            order_list = self._ctx.config.get("modules", "order", default=[])
        order_index = {str(mid): idx for idx, mid in enumerate(order_list or [])}
        return sorted(
            self.instances.values(),
            key=lambda module: (order_index.get(module.id, 10_000), -module.priority, module.id),
        )

    def get(self, mod_id: str) -> Optional[IslandModule]:
        return self.instances.get(mod_id)

    def stop_all(self) -> None:
        """Stop all active modules, continuing even if one module fails."""
        for mod_id in list(self.instances):
            self._stop_module(mod_id)

    def _start_module(self, mod_id: str, ctx: ModuleContext) -> None:
        inst: IslandModule | None = None
        try:
            inst = self.discovered[mod_id]()
            inst.ctx = ctx
            inst.start(ctx)
            inst._started = True
            self.instances[mod_id] = inst
            log.info("Started module '%s'", mod_id)
        except Exception:
            log.exception("Failed to start module '%s'", mod_id)
            if inst is not None:
                try:
                    inst.stop()
                except Exception:
                    log.exception("Failed rolling back partial startup for module '%s'", mod_id)
                finally:
                    inst._started = False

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
