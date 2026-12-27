from __future__ import annotations

from pathlib import Path
import sys
import uuid

from edge_island.core.config import DEFAULT_CONFIG
from edge_island.core.module_base import ModuleContext
from edge_island.core.module_loader import ModuleLoader
from edge_island.tests.qt_helpers import _ConfigStub


def test_module_loader_imports_on_demand_and_rolls_back_failed_start(tmp_path: Path) -> None:
    modules_dir = tmp_path / "modules"
    modules_dir.mkdir()
    module_id = f"audit_{uuid.uuid4().hex}"
    module_path = modules_dir / f"{module_id}.py"
    module_path.write_text(
        "from edge_island.core.module_base import IslandModule\n"
        "stop_called = False\n"
        f"class Probe(IslandModule):\n    id = {module_id!r}\n"
        "    def start(self, ctx): raise RuntimeError('probe startup failed')\n"
        "    def stop(self):\n        global stop_called\n        stop_called = True\n",
        encoding="utf-8",
    )
    loader = ModuleLoader(modules_dir)
    loader.discover()
    import_name = f"edge_island.modules.{module_id}"
    assert module_id in loader.available_ids
    assert module_id not in loader.discovered
    assert import_name not in sys.modules

    config = _ConfigStub({
        ("modules", "enabled"): [module_id],
        ("modules", "order"): [module_id],
    })
    context = ModuleContext(
        app_dir=tmp_path,
        config=config,
        theme=None,
        event_bus=None,
        activity_manager=None,
    )
    loader.sync_with_config(context)
    assert module_id not in loader.instances
    assert sys.modules[import_name].stop_called is True
    loader.stop_all()
    sys.modules.pop(import_name, None)


def test_module_discovery_includes_bundled_pages_and_skips_media_helpers() -> None:
    loader = ModuleLoader(Path(__file__).resolve().parents[1] / "modules")
    loader.discover()
    assert set(DEFAULT_CONFIG["modules"]["order"]) <= loader.available_ids
    helpers = {"media_art", "_media_artwork", "_media_backend", "_media_powershell", "_media_widgets"}
    assert loader.available_ids.isdisjoint(helpers)
    assert not loader.discovered
