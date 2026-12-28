from __future__ import annotations

from PySide6.QtCore import QBuffer, QByteArray, QIODevice
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication


def _qt_app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _png(image: QImage) -> bytes:
    data = QByteArray()
    buffer = QBuffer(data)
    assert buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buffer, "PNG")
    buffer.close()
    return bytes(data)


class _ConfigStub:
    def __init__(self, values: dict[tuple[str, ...], object] | None = None) -> None:
        self.values = values or {}
        self.data: dict = {}

    def get(self, *keys: str, default=None):
        return self.values.get(tuple(keys), default)
