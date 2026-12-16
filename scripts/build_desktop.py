"""Build the native desktop application for the host operating system."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main(*, output=None, work=None):
    data = ROOT / "src" / "lingua_atlas" / "data"
    resource = f"{data}:lingua_atlas/data"
    command = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed",
        "--onedir", "--name", "LinguaAtlas", "--paths", str(ROOT / "src"),
        "--add-data", resource,
    ]
    if output:
        command.extend(("--distpath", str(output)))
    if work:
        command.extend(("--workpath", str(work / "analysis"), "--specpath", str(work)))
    command.append(str(ROOT / "src" / "lingua_atlas" / "__main__.py"))
    return subprocess.call(command, cwd=ROOT)


if __name__ == "__main__":
    raise SystemExit(main())
