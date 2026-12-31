"""`canvaspanda update`, and the Windows launcher.

uv makes an unsigned canvaspanda.exe on each PC, which Windows' Smart App Control
can block. On Windows it is replaced by a canvaspanda.cmd that starts Python.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import __version__

INSTALLED_WITH_UV = (Path(sys.prefix) / "uv-receipt.toml").exists()


def update() -> int:
    uv = _find_uv()
    if not INSTALLED_WITH_UV or uv is None:
        print("This copy wasn't installed with the installer, so it can't update itself.\n"
              "Run the install command from the README again:\n"
              "  https://github.com/Yuvi42bit/CanvasPanda")
        return 1
    progress = "Updating CanvasPanda..."
    print(progress, end="", flush=True)
    # The new version's own code runs in a new Python; this one has the old loaded.
    fresh = [sys.executable, "-I", "-m", "canvaspanda"]
    output = ""
    for command in (
        [uv, "tool", "upgrade", "canvaspanda", "--reinstall-package", "canvaspanda"],
        [*fresh, "install-launcher"],
        [*fresh, "version"],
    ):
        code, output = _run(command)
        if code != 0:
            print("\n" + output)
            print("The update failed. Close every CanvasPanda window and try again.")
            return code
    version = output.split()[-1]
    result = (f"You already have the newest version, {version}." if version == __version__
              else f"Updated to {version}.")
    print("\r" + result.ljust(len(progress)))  # over the progress line
    return 0


def install_launcher() -> int:
    """Replace canvaspanda.exe with a canvaspanda.cmd. Does nothing off Windows."""
    if sys.platform != "win32" or not INSTALLED_WITH_UV:
        return 0
    uv = _find_uv()
    if uv is None:
        print("Couldn't set up the canvaspanda command: uv wasn't found.")
        return 1
    code, folder = _run([uv, "tool", "dir", "--bin"])
    if code != 0:
        print(folder)
        return code
    try:
        # cmd reads batch files in the console's OEM code page.
        text = launcher_text(sys.executable, os.environ.get("APPDATA", ""))
        Path(folder, "canvaspanda.cmd").write_bytes(text.encode("oem"))
        Path(folder, "canvaspanda.exe").unlink(missing_ok=True)
    except (OSError, UnicodeError) as exc:
        print(f"Couldn't set up the canvaspanda command: {exc}")
        return 1
    return 0


def launcher_text(python: str, appdata: str) -> str:
    appdata = appdata.rstrip("\\")
    if appdata and python.lower().startswith(appdata.lower() + "\\"):
        # Written as a variable so user names with special letters work.
        python = "%APPDATA%" + python[len(appdata):]
    else:
        python = python.replace("%", "%%")
    # The goto fails and ends the batch file before Python starts, so Ctrl+C
    # doesn't ask "Terminate batch job?". npm's launchers do the same.
    return ("@echo off\r\n"
            "goto #_undefined_# 2>NUL || title CanvasPanda & "
            f'"{python}" -I -m canvaspanda %*\r\n')


def _find_uv() -> str | None:
    found = shutil.which("uv")
    if found:
        return found
    for name in ("uv.exe", "uv"):
        path = Path.home() / ".local" / "bin" / name
        if path.exists():
            return str(path)
    return None


def _run(command: list[str]) -> tuple[int, str]:
    # Output is read quietly and only shown when something goes wrong. Run from
    # the home folder, so a copy of the source in the current one isn't used.
    try:
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace", cwd=Path.home())
    except OSError as exc:
        return 1, str(exc)
    return result.returncode, result.stdout.strip()
