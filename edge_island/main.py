"""Entry point for Edge Island."""

from __future__ import annotations

from pathlib import Path
import sys

# Ensure parent of edge_island/ is on sys.path when invoked as `python edge_island/main.py`
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from edge_island.core.app import EdgeIslandApp


def main() -> int:
    app = EdgeIslandApp()
    return app.run()


if __name__ == "__main__":
    raise SystemExit(main())
