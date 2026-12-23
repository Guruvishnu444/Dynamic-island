"""Entry point for Edge Island."""

from __future__ import annotations

from pathlib import Path
import sys

# Ensure parent of edge_island/ is on sys.path when invoked as `python edge_island/main.py`
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from PySide6.QtWidgets import QApplication

from edge_island.core.app import EdgeIslandApp
from edge_island.core.winutil import enable_per_monitor_dpi


def main() -> int:
    # Select DPI awareness before Qt creates its first native window.
    enable_per_monitor_dpi()
    qt_app = QApplication.instance() or QApplication(sys.argv)
    controller = EdgeIslandApp(qt_app)
    try:
        return controller.run()
    finally:
        controller._cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
