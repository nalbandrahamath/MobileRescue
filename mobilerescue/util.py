"""Shared helpers: locating external tools and running them safely."""
from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable, Iterable, Sequence


# Stop Windows GUI builds from flashing a console window for every adb/idevice call.
NO_WINDOW = {"creationflags": 0x08000000} if os.name == "nt" else {}


class ToolMissing(RuntimeError):
    """Raised when a required external binary is not installed."""

    def __init__(self, tool: str):
        self.tool = tool
        super().__init__(f"'{tool}' is not installed or not on PATH. Run 'mobilerescue doctor' for install help.")


class CommandFailed(RuntimeError):
    def __init__(self, args: Sequence[str], code: int, output: str):
        self.args_ = list(args)
        self.code = code
        self.output = output
        tail = output.strip().splitlines()[-5:]
        super().__init__(f"{Path(args[0]).name} exited with {code}: " + " | ".join(tail))


def _bundled_dirs() -> list[Path]:
    """Directories searched before PATH: a bundled bin/ (PyInstaller) and ./vendor/bin."""
    dirs = []
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        dirs += [exe_dir.parent / "Resources" / "tools" / "bin",  # macOS .app: Contents/Resources/tools/bin
                 exe_dir / "tools"]                               # Windows install dir: tools\*.exe
    base = getattr(sys, "_MEIPASS", None)
    if base:
        dirs.append(Path(base) / "bin")
    here = Path(__file__).resolve().parent.parent
    dirs.append(here / "vendor" / "bin")
    # Common install locations that may not be on PATH for GUI launches on macOS.
    dirs += [Path("/opt/homebrew/bin"), Path("/usr/local/bin"),
             Path.home() / "Library/Android/sdk/platform-tools",
             Path.home() / "Android/Sdk/platform-tools"]
    return dirs


def which(tool: str) -> str | None:
    exe = tool + (".exe" if os.name == "nt" else "")
    for d in _bundled_dirs():
        p = d / exe
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return shutil.which(tool)


def require(tool: str) -> str:
    path = which(tool)
    if not path:
        raise ToolMissing(tool)
    return path


def run(args: Sequence[str], timeout: float | None = 60, check: bool = True,
        binary: bool = False) -> str | bytes:
    """Run a tool and return its combined stdout (stderr appended)."""
    full = [require(args[0]), *args[1:]]
    proc = subprocess.run(full, capture_output=True, timeout=timeout, **NO_WINDOW)
    out = proc.stdout if binary else proc.stdout.decode("utf-8", "replace")
    err = proc.stderr.decode("utf-8", "replace")
    if check and proc.returncode != 0:
        raise CommandFailed(full, proc.returncode, (err or "") + (out if not binary else ""))
    if binary:
        return out
    return out if not err else out + ("\n" if out else "") + err


def run_stdout(args: Sequence[str], timeout: float | None = 60, check: bool = True) -> str:
    """Like run() but returns only stdout (for machine-parsable output)."""
    full = [require(args[0]), *args[1:]]
    proc = subprocess.run(full, capture_output=True, timeout=timeout, **NO_WINDOW)
    if check and proc.returncode != 0:
        raise CommandFailed(full, proc.returncode,
                            proc.stderr.decode("utf-8", "replace") + proc.stdout.decode("utf-8", "replace"))
    return proc.stdout.decode("utf-8", "replace")


def stream(args: Sequence[str], on_line: Callable[[str], None] | None = None,
           check: bool = True) -> int:
    """Run a long operation, forwarding each output line to on_line."""
    full = [require(args[0]), *args[1:]]
    on_line = on_line or (lambda s: print(s, flush=True))
    proc = subprocess.Popen(full, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            bufsize=1, text=True, errors="replace", **NO_WINDOW)
    assert proc.stdout is not None
    last: list[str] = []
    for line in proc.stdout:
        line = line.rstrip("\r\n")
        last = (last + [line])[-20:]
        on_line(line)
    code = proc.wait()
    if check and code != 0:
        raise CommandFailed(full, code, "\n".join(last))
    return code


def os_name() -> str:
    return {"Darwin": "macos", "Windows": "windows"}.get(platform.system(), "linux")


TOOLS = {
    "android": ["adb", "fastboot"],
    "ios": ["idevice_id", "ideviceinfo", "idevicepair", "idevicebackup2", "idevicediagnostics",
            "idevicesyslog", "idevicecrashreport", "ideviceinstaller", "idevicerestore",
            "ideviceenterrecovery", "irecovery"],
}

INSTALL_HINTS = {
    "macos": {
        "android": "brew install --cask android-platform-tools",
        "ios": "brew install libimobiledevice ideviceinstaller libirecovery   (idevicerestore: build from github.com/libimobiledevice/idevicerestore)",
    },
    "linux": {
        "android": "sudo apt install adb fastboot   (or android-tools on Fedora/Arch)",
        "ios": "sudo apt install libimobiledevice-utils ideviceinstaller usbmuxd libirecovery-1.0-dev idevicerestore",
    },
    "windows": {
        "android": "Download Android SDK Platform-Tools from developer.android.com and put adb.exe in vendor\\bin or PATH",
        "ios": "Install iTunes/Apple Devices (drivers) and libimobiledevice Windows builds; put the .exe files in vendor\\bin",
    },
}


def doctor() -> dict:
    """Report which external tools are available."""
    osn = os_name()
    result = {"os": osn, "python": sys.version.split()[0], "platforms": {}}
    for plat, tools in TOOLS.items():
        found = {t: which(t) for t in tools}
        result["platforms"][plat] = {"tools": found, "install": INSTALL_HINTS[osn][plat]}
    return result


def safe_name(s: str) -> str:
    keep = "-_.() "
    return "".join(c if c.isalnum() or c in keep else "_" for c in s).strip() or "device"


def ensure_dir(p: str | os.PathLike) -> Path:
    path = Path(p).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    return path


def first(items: Iterable, default=None):
    for i in items:
        return i
    return default
