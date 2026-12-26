"""Reproducible Windows onedir build using the pinned PyInstaller package."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys


PINNED_PYINSTALLER = "6.22.3"
EDGE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = EDGE_DIR.parent
DIST_DIR = EDGE_DIR / "dist"
BUILD_DIR = EDGE_DIR / "build"


def main() -> int:
    try:
        import PyInstaller
    except ImportError:
        print("Install edge_island/requirements-build.txt before building.", file=sys.stderr)
        return 2
    if PyInstaller.__version__ != PINNED_PYINSTALLER:
        print(
            f"Expected PyInstaller {PINNED_PYINSTALLER}; found {PyInstaller.__version__}. "
            "Install edge_island/requirements-build.txt.",
            file=sys.stderr,
        )
        return 2

    args = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
        "--distpath", str(DIST_DIR), "--workpath", str(BUILD_DIR),
        str(EDGE_DIR / "EdgeIsland.spec"),
    ]

    result = subprocess.run(args, cwd=PROJECT_ROOT, check=False)
    if result.returncode:
        return result.returncode

    output_dir = DIST_DIR / "EdgeIsland"
    shutil.copytree(EDGE_DIR / "themes", output_dir / "themes", dirs_exist_ok=True)
    shutil.copy2(EDGE_DIR / "packaging" / "EdgeIsland.ico", output_dir / "EdgeIsland.ico")
    modules_out = output_dir / "modules"
    modules_out.mkdir(parents=True, exist_ok=True)
    for module_file in (EDGE_DIR / "modules").glob("*.py"):
        shutil.copy2(module_file, modules_out / module_file.name)
    print(f"Build complete: {output_dir / 'EdgeIsland.exe'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
