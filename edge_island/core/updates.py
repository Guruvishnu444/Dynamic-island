"""Signed, per-user Windows updates distributed through GitHub Releases."""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from PySide6.QtCore import QObject, QTimer, Signal

from edge_island import __version__
from edge_island.core.persistence import atomic_write_text
from edge_island.core.release_key import PUBLIC_KEY

log = logging.getLogger(__name__)
RELEASES = "https://github.com/Guruvishnu444/Dynamic-island/releases"
ASSET = "EdgeIslandSetup.exe"
MANIFEST = "EdgeIsland-update.json"
MAX_SIZE = 256 * 1024 * 1024
MAX_METADATA = 4096
_HOSTS = {"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"}


def installed() -> bool:
    return bool(getattr(sys, "frozen", False)) and Path(sys.executable).with_name("installed.ini").is_file()


def version_tuple(value: str) -> tuple[int, ...]:
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9]\d{0,4})(?:\.(?:0|[1-9]\d{0,4})){2}", value, re.ASCII):
        raise ValueError("Expected a stable three-part version")
    return tuple(map(int, value.split(".")))


def message(payload: dict) -> bytes:
    return b"EdgeIsland/Windows-x64/v1\n" + json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()


def verify_manifest(raw: bytes) -> dict:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    if len(raw) > MAX_METADATA:
        raise ValueError("Oversized release metadata")
    data = json.loads(raw)
    if not isinstance(data, dict) or set(data) != {"version", "size", "sha256", "signature"}:
        raise ValueError("Invalid release metadata")
    version_tuple(data["version"])
    if type(data["size"]) is not int or not 0 < data["size"] <= MAX_SIZE:
        raise ValueError("Invalid download size")
    if not isinstance(data["sha256"], str) or not re.fullmatch("[a-f0-9]{64}", data["sha256"]):
        raise ValueError("Invalid installer digest")
    signature = base64.b64decode(data.pop("signature"), validate=True)
    Ed25519PublicKey.from_public_bytes(PUBLIC_KEY).verify(signature, message(data))
    return data


class ReleaseRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urlsplit(newurl)
        if parsed.scheme != "https" or parsed.netloc not in _HOSTS:
            raise ValueError("Unexpected release redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url: str):
    req = Request(url, headers={"User-Agent": f"EdgeIsland/{__version__}", "Cache-Control": "no-cache"})
    return build_opener(ReleaseRedirect()).open(req, timeout=20)


def _valid_file(path: Path, data: dict) -> bool:
    if not path.is_file() or path.is_symlink() or path.stat().st_size != data["size"]:
        return False
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() == data["sha256"]


def stage_update(folder: Path, cancel: threading.Event) -> str | None:
    """Write the ready marker last, so interrupted downloads are never installed."""
    with _open(f"{RELEASES}/latest/download/{MANIFEST}") as reply:
        raw = reply.read(MAX_METADATA + 1)
    info = verify_manifest(raw)
    version = info["version"]
    if version_tuple(version) <= version_tuple(__version__) or cancel.is_set():
        return None
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / ASSET
    if not _valid_file(target, info):
        with tempfile.NamedTemporaryFile(dir=folder, suffix=".part", delete=False) as out:
            part = Path(out.name)
        try:
            with _open(f"{RELEASES}/download/v{version}/{ASSET}") as reply, part.open("wb") as out:
                remaining = info["size"]
                while remaining and not cancel.is_set():
                    block = reply.read(min(remaining, 256 * 1024))
                    if not block:
                        raise ValueError("Incomplete download")
                    out.write(block)
                    remaining -= len(block)
                if cancel.is_set():
                    return None
                if reply.read(1):
                    raise ValueError("Oversized download")
            if not _valid_file(part, info):
                raise ValueError("Installer does not match the signed release")
            os.replace(part, target)
        finally:
            part.unlink(missing_ok=True)
    if cancel.is_set():
        return None
    atomic_write_text(folder / MANIFEST, raw.decode("utf-8"))
    return version


def launch_pending(folder: Path) -> bool:
    """Verify again at launch, consuming the marker to avoid restart loops."""
    marker = folder / MANIFEST
    if not marker.is_file():
        return False
    try:
        with marker.open("rb") as f:
            data = verify_manifest(f.read(MAX_METADATA + 1))
        marker.unlink()
        installer = folder / ASSET
        if version_tuple(data["version"]) <= version_tuple(__version__) or not _valid_file(installer, data):
            return False
        subprocess.Popen(
            [str(installer), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
             "/NOCLOSEAPPLICATIONS", "/NORESTARTAPPLICATIONS", "/EDGEUPDATE=1"],
            cwd=folder, close_fds=True,
        )
        return True
    except Exception:
        log.warning("Update rejected or could not start. Continuing with the current version.", exc_info=True)
        return False


class UpdateService(QObject):
    """Only the installed app checks for updates. Keep I/O off the Qt thread."""
    finished = Signal(str, bool)

    def __init__(self, folder: Path, tray, quit_app, parent: QObject):
        super().__init__(parent)
        self.folder, self.tray, self.quit_app = folder, tray, quit_app
        self.cancel = threading.Event()
        self.busy = self.ready = False
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._scheduled)
        self.finished.connect(self._complete)
        tray.set_update_action(self.manual)

    def configure(self, enabled: bool) -> None:
        if enabled and not self.timer.isActive():
            self.timer.start(30_000)
        elif not enabled:
            self.timer.stop()
            self.cancel.set()

    def _scheduled(self) -> None:
        self.timer.start(24 * 60 * 60 * 1000)
        if not self.ready:
            self.check(False)

    def manual(self) -> None:
        if not self.ready:
            self.check(True)
        elif launch_pending(self.folder):
            self.quit_app()
        else:
            self.ready = False
            self.tray.set_update_status()
            self.tray.notify("Edge Island", "Update could not start. Check again or download the latest setup.")

    def check(self, manual: bool) -> None:
        if self.busy:
            return
        self.busy = True
        self.tray.set_update_status("Checking for updates…", False)
        self.cancel = threading.Event()
        threading.Thread(target=self._worker, args=(manual, self.cancel), daemon=True, name="EdgeIslandUpdate").start()

    def _worker(self, manual: bool, cancel: threading.Event) -> None:
        try:
            result = stage_update(self.folder, cancel) or ""
        except Exception:
            log.warning("Update check failed", exc_info=True)
            result = "error"
        try:
            self.finished.emit(result if not cancel.is_set() else "", manual and not cancel.is_set())
        except RuntimeError:
            pass  # Qt has already shut down.

    def _complete(self, result: str, manual: bool) -> None:
        self.busy = False
        self.ready = result not in ("", "error")
        if self.ready:
            self.tray.set_update_status(f"Install {result} and restart")
            hint = "It will install at next launch." if self.timer.isActive() else "Choose Install in the tray menu."
            self.tray.notify("Edge Island", f"Version {result} is ready. {hint}")
        else:
            self.tray.set_update_status()
            if manual:
                self.tray.notify("Edge Island", "Update check failed. Try again later." if result else "You’re up to date.")
