"""Reproducible Windows onedir build using the pinned PyInstaller package."""

from __future__ import annotations

from importlib.metadata import distribution
from pathlib import Path
import shutil
import subprocess
import sys


PINNED_PYINSTALLER = "6.22.3"
EDGE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = EDGE_DIR.parent
DIST_DIR = EDGE_DIR / "dist"
BUILD_DIR = EDGE_DIR / "build"


def copy_notices(bundle: Path) -> None:
    """Ship the project license and dependency notices with every Windows build."""
    shutil.copyfile(EDGE_DIR / "LICENSE", bundle / "LICENSE.txt")
    out = bundle / "licenses"
    shutil.copytree(EDGE_DIR / "packaging" / "licenses", out, dirs_exist_ok=True)
    shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", out / "Python.txt")
    notices = ["Edge Island uses the following runtime packages.", ""]
    for requirement in (EDGE_DIR / "requirements.txt").read_text(encoding="utf-8").splitlines():
        if not requirement.strip() or requirement.startswith("#"):
            continue
        name, version = requirement.split("==")
        dist = distribution(name)
        if dist.version != version:
            raise SystemExit(f"Expected {requirement}, found {dist.version}")
        notices.append(f"{name} {version}   https://pypi.org/project/{name}/{version}/")
        for file in dist.files or ():
            if ".dist-info/" not in str(file) or not file.name.lower().startswith(("license", "notice", "copying")):
                continue
            dest = out / name / Path(*file.parts[1:])
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(dist.locate_file(file), dest)
    notices += [
        "", "Qt, PySide6 and Shiboken are dynamically linked under the GNU LGPL version 3.",
        "Copyright The Qt Company Ltd. and contributors. See the included LGPL and GPL texts.",
        "Sources and build instructions for the matching Qt and Qt for Python versions:",
        "https://download.qt.io/archive/qt/ and https://download.qt.io/archive/QtForPython/",
        "The shared libraries in _internal may be replaced with compatible modified versions.",
    ]
    (out / "ThirdParty.txt").write_text("\n".join(notices) + "\n", encoding="utf-8")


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
    copy_notices(output_dir)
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
