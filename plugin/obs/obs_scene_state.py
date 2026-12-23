"""OBS scene state: reads scene list directly from OBS config on disk."""

import functools
import json
import shutil
import subprocess
from pathlib import Path

from talon import Context, Module, app, settings

mod = Module()
ctx = Context()

mod.list("obs_scene_names", desc="Available OBS scene names")

OBS_SCENE_FILE = (
    Path.home()
    / "Library"
    / "Application Support"
    / "obs-studio"
    / "basic"
    / "scenes"
    / "Untitled.json"
)
# Homebrew's and python.org's; Talon's PATH usually holds neither folder.
_INSTALLED_PYTHONS = ("/opt/homebrew/bin/python3", "/usr/local/bin/python3")

# Shared prelude injected into all OBS WebSocket scripts
_OBS_PRELUDE = """
import subprocess, sys
pw = subprocess.run(
    ["security", "find-generic-password", "-s", "obs-websocket", "-w"],
    capture_output=True, text=True, timeout=3,
).stdout.strip()
import obsws_python as obs
cl = obs.ReqClient(host="localhost", port=4455, password=pw, timeout=2)
"""

_scenes: list[str] = []
_current_scene: str = ""


def _imports_obs_client(python: str) -> bool:
    try:
        result = subprocess.run(
            [python, "-c", "import obsws_python"], capture_output=True, timeout=5
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


# A failed search raises, which the cache does not keep, so installing obsws-python
# takes effect without a Talon restart.
@functools.cache
def _find_obs_python() -> str:
    """The first Python on this Mac that can import obsws_python. A Mac often has
    several, and the python3 on Talon's PATH is usually Apple's, which cannot."""
    pyenv = sorted(Path.home().glob(".pyenv/versions/*/bin/python3"), reverse=True)
    for python in (shutil.which("python3"), *map(str, pyenv), *_INSTALLED_PYTHONS):
        if python and _imports_obs_client(python):
            return python
    raise FileNotFoundError(
        "no Python here can import obsws_python; install obsws-python for one, "
        "or set user.mode_indicator_obs_python to one that has it"
    )


def _obs_python() -> str:
    return settings.get("user.mode_indicator_obs_python", "") or _find_obs_python()


def _run_obs_script(script: str, *args: str) -> str:
    """Run a Python snippet via _obs_python with OBS WebSocket credentials."""
    try:
        result = subprocess.run(
            [_obs_python(), "-c", script, *args],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode != 0 and result.stderr:
            print(f"OBS: {result.stderr.strip()}")
        return result.stdout.strip()
    except Exception as e:
        print(f"OBS: error: {e}")
        return ""


def get_scenes() -> list[str]:
    return _scenes


def get_current_scene() -> str:
    return _current_scene


def _fetch_current_scene() -> str:
    """Query OBS websocket for the actual current program scene."""
    import subprocess

    _QUERY_SCRIPT = """
import subprocess, json
pw = subprocess.run(
    ["security", "find-generic-password", "-s", "obs-websocket", "-w"],
    capture_output=True, text=True, timeout=3,
).stdout.strip()
import obsws_python as obs
cl = obs.ReqClient(host="localhost", port=4455, password=pw, timeout=2)
print(cl.get_current_program_scene().scene_name)
"""
    try:
        result = subprocess.run(
            [_obs_python(), "-c", _QUERY_SCRIPT],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    except Exception as e:
        print(f"OBS scenes: websocket query error: {e}")
    return ""


def load_scenes():
    """Read scene list from OBS config file, current scene from websocket."""
    global _scenes, _current_scene
    if not OBS_SCENE_FILE.parent.is_dir():
        return  # OBS has never run on this computer, so there is nothing to ask
    try:
        data = json.loads(OBS_SCENE_FILE.read_text())
        _scenes = [
            s["name"]
            for s in data.get("sources", [])
            if s.get("versioned_id") == "scene"
        ]
        ctx.lists["user.obs_scene_names"] = {name.lower(): name for name in _scenes}
    except Exception as e:
        print(f"OBS scenes: error reading {OBS_SCENE_FILE}: {e}")
    # Get live current scene from websocket (falls back to disk value)
    live = _fetch_current_scene()
    if live:
        _current_scene = live
    elif not _current_scene:
        try:
            data = json.loads(OBS_SCENE_FILE.read_text())
            _current_scene = data.get("current_scene", "")
        except Exception:
            pass


def switch_scene(name: str):
    """Switch OBS scene via websocket subprocess (file is read-only for current scene)."""
    import subprocess

    _SWITCH_SCRIPT = """
import subprocess, sys
pw = subprocess.run(
    ["security", "find-generic-password", "-s", "obs-websocket", "-w"],
    capture_output=True, text=True, timeout=3,
).stdout.strip()
import obsws_python as obs
cl = obs.ReqClient(host="localhost", port=4455, password=pw, timeout=2)
cl.set_current_program_scene(name=sys.argv[1])
"""
    try:
        subprocess.run(
            [_obs_python(), "-c", _SWITCH_SCRIPT, name],
            capture_output=True,
            timeout=5,
        )
        global _current_scene
        _current_scene = name
    except Exception as e:
        print(f"OBS scenes: switch error: {e}")


def start_stream():
    """Start OBS stream via WebSocket."""
    _run_obs_script(_OBS_PRELUDE + "cl.start_stream()")


def stop_stream():
    """Stop OBS stream via WebSocket."""
    _run_obs_script(_OBS_PRELUDE + "cl.stop_stream()")


def start_recording():
    """Start OBS recording via WebSocket."""
    _run_obs_script(_OBS_PRELUDE + "cl.start_record()")


def stop_recording():
    """Stop OBS recording via WebSocket."""
    _run_obs_script(_OBS_PRELUDE + "cl.stop_record()")


def set_mics_muted(muted: bool):
    """Mute or unmute all coreaudio_input_capture sources in OBS."""
    script = (
        _OBS_PRELUDE
        + """
muted = sys.argv[1] == "true"
for inp in cl.get_input_list().inputs:
    if inp.get("inputKind") == "coreaudio_input_capture":
        cl.set_input_mute(name=inp["inputName"], muted=muted)
"""
    )
    _run_obs_script(script, "true" if muted else "false")


def on_ready():
    load_scenes()


app.register("ready", on_ready)
