"""Small same-directory atomic text writes for runtime JSON and config files."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import tempfile
import time


def _replace_file(source: Path, target: Path) -> None:
    """Allow a brief Windows file lock to clear without losing the atomic write."""
    for delay in (0.005, 0.015, 0.030):
        try:
            os.replace(source, target)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32):
                raise
            time.sleep(delay)
    os.replace(source, target)


def atomic_write_text(path: Path, text: str, *, keep_backup: bool = False) -> None:
    """Replace *path* only after all bytes have been written successfully."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
            delete=False,
        ) as handle:
            temp_path = Path(handle.name)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())

        if keep_backup and path.exists():
            backup = path.with_suffix(path.suffix + ".bak")
            backup_tmp = backup.with_suffix(backup.suffix + ".tmp")
            shutil.copy2(path, backup_tmp)
            _replace_file(backup_tmp, backup)
        _replace_file(temp_path, path)
        temp_path = None
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
