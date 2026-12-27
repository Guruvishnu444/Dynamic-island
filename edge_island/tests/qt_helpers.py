from __future__ import annotations

from PySide6.QtWidgets import QApplication


def _qt_app() -> QApplication:
    return QApplication.instance() or QApplication([])


class _ConfigStub:
    def __init__(self, values: dict[tuple[str, ...], object] | None = None) -> None:
        self.values = values or {}
        self.data: dict = {}

    def get(self, *keys: str, default=None):
        return self.values.get(tuple(keys), default)
