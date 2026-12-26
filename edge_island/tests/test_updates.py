"""No network, real installers or private publisher key needed."""
import base64
import hashlib
from io import BytesIO
import json
import threading
from unittest.mock import Mock

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from PySide6.QtWidgets import QApplication
import pytest

from edge_island.core import updates
from edge_island.core.config import DEFAULT_CONFIG


@pytest.fixture
def feed(monkeypatch):
    key = Ed25519PrivateKey.generate()
    monkeypatch.setattr(updates, "PUBLIC_KEY", key.public_key().public_bytes_raw())
    monkeypatch.setattr(updates, "__version__", "1.0.2")

    def supply(version="1.0.10", body=b"setup"):
        data = {"version": version, "size": 5, "sha256": hashlib.sha256(b"setup").hexdigest()}
        data["signature"] = base64.b64encode(key.sign(updates.message(data))).decode()
        raw = json.dumps(data).encode()
        responses = {f"{updates.RELEASES}/latest/download/{updates.MANIFEST}": raw,
                     f"{updates.RELEASES}/download/v{version}/{updates.ASSET}": body}
        read = Mock(side_effect=lambda url: BytesIO(responses[url]))
        monkeypatch.setattr(updates, "_open", read)
        return read, raw

    return supply


@pytest.mark.parametrize("version", ["0.9.9", "1.0.2"])
def test_no_download_for_older_or_current_version(tmp_path, feed, version):
    read, raw = feed(version)
    assert updates.stage_update(tmp_path, threading.Event()) is None
    assert read.call_count == 1
    (tmp_path / updates.MANIFEST).write_bytes(raw)
    (tmp_path / updates.ASSET).write_bytes(b"setup")
    assert not updates.launch_pending(tmp_path)


def test_signed_upgrade_launched_once(tmp_path, feed, monkeypatch):
    read, _ = feed()
    assert updates.stage_update(tmp_path, threading.Event()) == "1.0.10"
    assert updates.stage_update(tmp_path, threading.Event()) == "1.0.10"
    assert read.call_count == 3  # Already verified the cached installer on the second check.
    launch = Mock()
    monkeypatch.setattr(updates.subprocess, "Popen", launch)
    assert updates.launch_pending(tmp_path)
    assert not updates.launch_pending(tmp_path)
    launch.assert_called_once()
    args = launch.call_args.args[0]
    assert args[0] == str(tmp_path / updates.ASSET)
    assert {"/EDGEUPDATE=1", "/NORESTART", "/NOCLOSEAPPLICATIONS"} <= set(args)


@pytest.mark.parametrize("body", [b"shorter", b"bad", b"wrong"])
def test_invalid_download_never_marked_ready(tmp_path, feed, body):
    feed(body=body)
    with pytest.raises(ValueError):
        updates.stage_update(tmp_path, threading.Event())
    assert not list(tmp_path.iterdir())


def test_tamper_before_install(tmp_path, feed, monkeypatch):
    feed()
    updates.stage_update(tmp_path, threading.Event())
    (tmp_path / updates.ASSET).write_bytes(b"other")
    launch = Mock()
    monkeypatch.setattr(updates.subprocess, "Popen", launch)
    assert not updates.launch_pending(tmp_path)
    launch.assert_not_called()


def test_manifest_signature_and_bounds(feed):
    _, raw = feed()
    with pytest.raises(InvalidSignature):
        updates.verify_manifest(raw.replace(b"1.0.10", b"9.8.7"))
    with pytest.raises(ValueError):
        updates.verify_manifest(raw + b" " * updates.MAX_METADATA)
    with pytest.raises(ValueError):
        updates.verify_manifest(raw.replace(b"1.0.10", b"../setup"))
    with pytest.raises(ValueError):
        updates.verify_manifest(raw.replace(b'"size": 5', b'"size": 999999999'))


@pytest.mark.parametrize("target", ["http://github.com/x", "https://github.com.example.org/x"])
def test_refuses_untrusted_redirect(target):
    with pytest.raises(ValueError):
        updates.ReleaseRedirect().redirect_request(None, None, 302, None, {}, target)


def test_cancel_disables_background_checks(tmp_path, feed):
    app = QApplication.instance() or QApplication([])
    service = updates.UpdateService(tmp_path, Mock(), Mock(), app)
    service.configure(DEFAULT_CONFIG["general"]["automatic_updates"])
    assert service.timer.isActive()
    service.configure(False)
    assert not service.timer.isActive()
    read, _ = feed()
    assert updates.stage_update(tmp_path, service.cancel) is None
    assert read.call_count == 1
    assert not list(tmp_path.iterdir())


def test_source_and_portable_apps_do_not_self_update(tmp_path, monkeypatch):
    monkeypatch.setattr(updates.sys, "executable", str(tmp_path / "EdgeIsland.exe"))
    monkeypatch.setattr(updates.sys, "frozen", True, raising=False)
    assert not updates.installed()
    (tmp_path / "installed.ini").touch()
    assert updates.installed()
    monkeypatch.setattr(updates.sys, "frozen", False)
    assert not updates.installed()
