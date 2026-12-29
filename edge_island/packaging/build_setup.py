"""Build a standalone per-user Windows installer with PyInstaller and Inno Setup 6."""
from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
APP = HERE.parent
sys.path.insert(0, str(APP.parent))

from edge_island import __version__, build


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iscc", default="ISCC.exe", help="Path to Inno Setup 6 compiler")
    parser.add_argument("--skip-build", action="store_true", help="Reuse an existing staging build")
    args = parser.parse_args()
    build.DIST_DIR = APP / "build" / "windows" / "dist"
    build.BUILD_DIR = APP / "build" / "windows" / "temp"
    if not args.skip_build and build.main():
        raise SystemExit("App build failed")
    bundle = build.DIST_DIR / "EdgeIsland"
    if not (bundle / "EdgeIsland.exe").is_file():
        raise SystemExit("Build the app before compiling setup")
    if args.skip_build:
        build.copy_notices(bundle)
    subprocess.run([args.iscc, "/Qp", f"/DMyVersion={__version__}", str(HERE / "EdgeIsland.iss")],
                   cwd=HERE, check=True)
    print(APP / "dist" / "installer" / "EdgeIslandSetup.exe")


if __name__ == "__main__":
    main()
