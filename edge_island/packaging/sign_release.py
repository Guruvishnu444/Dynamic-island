"""Create and sign the Edge Island update manifest on the publisher's Windows account."""
from __future__ import annotations

import argparse
import base64
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import sys

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
KEY_FILE = Path(os.environ["LOCALAPPDATA"]) / "EdgeIslandPublisher" / "ed25519.dpapi"
PUBLIC_FILE = ROOT / "edge_island/core/release_key.py"


class Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def protect(raw: bytes, *, decrypt: bool = False) -> bytes:
    """Windows DPAPI binds this file to the publisher's Windows profile."""
    buffer = ctypes.create_string_buffer(raw)
    src = Blob(len(raw), ctypes.addressof(buffer))
    dest = Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    func = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    if not func(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(dest)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(dest.data, dest.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(dest.data))


def key_for_release(init: bool) -> Ed25519PrivateKey:
    if not KEY_FILE.exists():
        if not init or PUBLIC_FILE.exists():
            raise SystemExit("Missing original signing key. Use the publisher's Windows account.")
        key = Ed25519PrivateKey.generate()
        KEY_FILE.parent.mkdir(exist_ok=True, parents=True)
        with KEY_FILE.open("xb") as f:
            f.write(protect(key.private_bytes_raw()))
    key = Ed25519PrivateKey.from_private_bytes(protect(KEY_FILE.read_bytes(), decrypt=True))
    public = key.public_key().public_bytes_raw().hex()
    if init and not PUBLIC_FILE.exists():
        with PUBLIC_FILE.open("x", encoding="ascii", newline="\n") as out:
            out.write('"""Public verification key for official Edge Island releases."""\n\n')
            out.write(f'PUBLIC_KEY = bytes.fromhex("{public}")\n')
    from edge_island.core.release_key import PUBLIC_KEY
    if bytes.fromhex(public) != PUBLIC_KEY:
        raise SystemExit("Signing key does not match the public key in this checkout.")
    return key


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--init", action="store_true")
    parser.add_argument("installer", type=Path, nargs="?")
    args = parser.parse_args()
    key = key_for_release(args.init)
    if args.init:
        print("Publisher key ready. Only the public key is stored in the project.")
        return
    from edge_island import __version__
    from edge_island.core.updates import ASSET, MANIFEST, message, verify_manifest

    path = args.installer
    if not path or path.name != ASSET or not path.is_file():
        parser.error(f"Expected the built {ASSET}")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    payload = {"version": __version__, "size": path.stat().st_size, "sha256": digest}
    signature = key.sign(message(payload))
    raw = json.dumps({**payload, "signature": base64.b64encode(signature).decode("ascii")}, indent=2)
    verify_manifest(raw.encode())
    path.with_name(MANIFEST).write_text(raw + "\n", encoding="ascii", newline="\n")
    path.with_name("SHA256SUMS.txt").write_text(f"{digest}  {ASSET}\n", encoding="ascii", newline="\n")
    print(f"Signed Edge Island {__version__} update manifest, SHA-256 {digest}")


if __name__ == "__main__":
    main()
