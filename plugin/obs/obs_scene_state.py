"""OBS scene state: the scenes of the collection OBS has open, and which one is live."""

import json
import re
import subprocess
from pathlib import Path

from talon import Context, Module, actions, app

from .obs_python import obs_python

mod = Module()
ctx = Context()

mod.list("obs_scene_names", desc="Available OBS scene names")

OBS_DIR = Path.home() / "Library" / "Application Support" / "obs-studio"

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


def _run_obs_script(script: str, *args: str) -> str:
    """Run a Python snippet via obs_python with OBS WebSocket credentials."""
    try:
        result = subprocess.run(
            [obs_python(), "-c", script, *args],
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


def _saved_collection_file() -> Path:
    """The scene collection file OBS last recorded as open."""
    name = "Untitled"  # OBS's own default, when it has recorded none
    user_ini = OBS_DIR / "user.ini"
    if user_ini.is_file():
        text = user_ini.read_text(encoding="utf-8")
        # SceneCollection, beside it, is no help: two files can hold the same name.
        if found := re.search(r"^SceneCollectionFile=(.+)$", text, re.MULTILINE):
            name = found[1]
    # OBS 31 and later record the extension; settings carried over from before do not.
    return OBS_DIR / "basic" / "scenes" / f"{name.removesuffix('.json')}.json"


def _read_saved_scenes() -> tuple[list[str], str]:
    """Scene names, oldest first, and the current scene, from OBS's files."""
    try:
        data = json.loads(_saved_collection_file().read_bytes())
    except Exception as e:
        print(f"OBS scenes: error reading the saved scene collection: {e}")
        return [], ""
    names = [
        s["name"] for s in data.get("sources", []) if s.get("versioned_id") == "scene"
    ]
    return names, data.get("current_scene", "")


def _fetch_live_scenes() -> tuple[list[str], str]:
    """Scene names, top of OBS's Scenes dock first, and the current program scene, from
    the running OBS. Both are empty when OBS does not answer."""
    _QUERY_SCRIPT = """
import subprocess, json
pw = subprocess.run(
    ["security", "find-generic-password", "-s", "obs-websocket", "-w"],
    capture_output=True, text=True, timeout=3,
).stdout.strip()
import obsws_python as obs
cl = obs.ReqClient(host="localhost", port=4455, password=pw, timeout=2)
live = cl.get_scene_list()
# obs-websocket lists the bottom of the dock first.
names = [scene["sceneName"] for scene in reversed(live.scenes)]
print(json.dumps([names, live.current_program_scene_name]))
"""
    try:
        result = subprocess.run(
            [obs_python(), "-c", _QUERY_SCRIPT],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0:
            names, current = json.loads(result.stdout)
            return names, current or ""
    except Exception as e:
        print(f"OBS scenes: websocket query error: {e}")
    return [], ""


def load_scenes():
    """Load the scenes of the collection OBS has open, and its current scene.

    A running OBS is asked, because it records which collection is open only when it
    quits. The saved file answers while OBS is closed, and also sets the order that
    letters count in: a new scene goes last there, so the others keep their letters,
    which dragging scenes around in OBS would otherwise change.
    """
    global _scenes, _current_scene
    if not OBS_DIR.is_dir():
        return  # OBS has never run on this computer, so there is nothing to ask
    saved, saved_current = _read_saved_scenes()
    live, live_current = _fetch_live_scenes()
    position = {name: i for i, name in enumerate(saved)}
    names = sorted(live, key=lambda name: position.get(name, len(saved))) or saved
    if names:
        _scenes = names
        # Talon drops a list entry holding anything but words, such as "[1080p]" or
        # "+", so each name gets spoken forms: "ten eighty p chat plus cam".
        ctx.lists["user.obs_scene_names"] = actions.user.create_spoken_forms_from_map(
            {name: name for name in names}, generate_subsequences=False
        )
    _current_scene = live_current or _current_scene or saved_current


def _failure_reason(result: subprocess.CompletedProcess) -> str:
    """The last line of a failed script's stderr: for an uncaught error, the error and
    its message, such as OBS refusing a scene name or OBS not listening."""
    lines = result.stderr.strip().splitlines()
    return lines[-1] if lines else f"exit status {result.returncode}"


def switch_scene(name: str):
    """Ask OBS to switch to the named scene.

    The scene becomes current only once OBS has switched. The overlay highlights the
    current scene, and the broadcast commands skip a switch to it, so claiming a scene
    OBS refused would show the wrong one and make saying it again do nothing.
    """
    global _current_scene
    script = _OBS_PRELUDE + "cl.set_current_program_scene(name=sys.argv[1])"
    try:
        result = subprocess.run(
            [obs_python(), "-c", script, name],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except Exception as e:
        print(f"OBS scenes: could not switch to {name!r}: {e}")
        return
    if result.returncode != 0:
        print(f"OBS scenes: could not switch to {name!r}: {_failure_reason(result)}")
        return
    _current_scene = name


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
