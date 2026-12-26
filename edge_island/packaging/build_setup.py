"""Build a standalone per-user Windows installer with PyInstaller and Inno Setup 6."""
from __future__ import annotations

import argparse
from importlib.metadata import distribution
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
APP = HERE.parent
sys.path.insert(0, str(APP.parent))

from edge_island import __version__, build


def copy_notices(bundle: Path) -> None:
    out = bundle / "licenses"
    shutil.copytree(HERE / "licenses", out, dirs_exist_ok=True)
    shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", out / "Python.txt")
    notices = ["Edge Island uses the following runtime packages.", ""]
    for requirement in (APP / "requirements.txt").read_text(encoding="utf-8").splitlines():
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
    copy_notices(bundle)
    subprocess.run([args.iscc, "/Qp", f"/DMyVersion={__version__}", str(HERE / "EdgeIsland.iss")],
                   cwd=HERE, check=True)
    print(APP / "dist" / "installer" / "EdgeIslandSetup.exe")


if __name__ == "__main__":
    main()
