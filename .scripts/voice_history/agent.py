"""The launchd job that imports once an hour and when you log in (macOS)."""

import os
import plistlib
import subprocess
import sys
import time
from pathlib import Path

LABEL = "com.trillium.voice-history"
SCRIPT = Path(__file__).resolve().parent.parent / "voice-history"


def _plist_path(home):
    return Path(home, "Library", "LaunchAgents", f"{LABEL}.plist")


def _launchctl(*args):
    return subprocess.run(["/bin/launchctl", *args], capture_output=True, text=True)


def _target():
    return f"gui/{os.getuid()}"


def job(log):
    """Runs from the checkout, so a merged change is in the next import without a reinstall."""
    return {
        "Label": LABEL,
        "ProgramArguments": [
            "/usr/bin/python3",
            "-I",
            str(SCRIPT),
            "import",
            "--quiet",
        ],
        "StartInterval": 3600,
        "RunAtLoad": True,
        "ProcessType": "Background",
        "LowPriorityIO": True,
        "Nice": 10,
        "StandardErrorPath": str(log),
    }


def install(home, log):
    if sys.platform != "darwin":
        raise ValueError("the hourly import needs macOS")
    path = _plist_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(plistlib.dumps(job(log)))
    uninstall_job()
    loaded = _launchctl("bootstrap", _target(), str(path))
    if loaded.returncode:
        raise RuntimeError(f"launchd did not load {LABEL}: {loaded.stderr.strip()}")


def uninstall_job():
    _launchctl("bootout", f"{_target()}/{LABEL}")
    # Until launchd has dropped the old job, bootstrap fails with "5: Input/output error".
    for _ in range(50):
        if not is_loaded():
            return
        time.sleep(0.1)


def uninstall(home):
    uninstall_job()
    _plist_path(home).unlink(missing_ok=True)


def is_loaded():
    if sys.platform != "darwin":
        return False
    return _launchctl("print", f"{_target()}/{LABEL}").returncode == 0
