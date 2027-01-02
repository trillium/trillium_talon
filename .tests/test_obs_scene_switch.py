"""plugin/obs: a broadcast scene command that OBS does not carry out.

Intent: talon.log says why, and the overlay keeps the scene OBS is really on. The switch
used to drop its script's exit status and errors and mark the scene asked for as current
anyway. So a failed switch logged nothing, the overlay highlighted a scene OBS was not
on, and saying that scene again did nothing, because a switch to the current scene is
skipped.

Talon writes print() to talon.log. The stand-in obsws_python fails as the real client
does: it cannot connect while OBS is closed, and a scene name OBS does not have gets
obs-websocket's code 600 and comment. `security` is a stand-in too, so no test reads a
real keychain. The scene names are from a real OBS scene collection.
"""

import json
import sys

import pytest

OBS_CLIENT = """\
import json, os
class OBSSDKRequestError(Exception):
    pass
def running():
    with open(os.environ["OBS_OPEN"]) as f:
        return json.load(f)
class ReqClient:
    def __init__(self, host, port, password, timeout):
        if not os.path.exists(os.environ["OBS_OPEN"]):
            raise ConnectionRefusedError(61, "Connection refused")
    def get_scene_list(self):
        obs = running()
        scenes = [{"sceneName": n} for n in obs["dock"][::-1]]
        return type("GetSceneList", (), {
            "scenes": scenes, "current_program_scene_name": obs["program"]})
    def set_current_program_scene(self, name):
        obs = running()
        if name not in obs["dock"]:
            raise OBSSDKRequestError(
                "Request SetCurrentProgramScene returned code 600. With message: "
                f"No source was found by the name of `{name}` within the canvas `Main`.")
        obs["program"] = name
        with open(os.environ["OBS_OPEN"], "w") as f:
            json.dump(obs, f)
"""

SCENES = ["[1080p] Starting Soon", "[1080p] Webcam", "[1080p] Screen + Side (Private)"]


class Obs:
    """OBS's saved scene collection, and an OBS that may be running."""

    def __init__(self, root):
        self.running = root / "running.json"
        config = root / "Library" / "Application Support" / "obs-studio"
        (config / "basic" / "scenes").mkdir(parents=True)
        (config / "user.ini").write_text("[Basic]\nSceneCollectionFile=Untitled.json\n")
        sources = [{"name": n, "id": "scene", "versioned_id": "scene"} for n in SCENES]
        saved = {"name": "Untitled", "current_scene": SCENES[0], "sources": sources}
        (config / "basic" / "scenes" / "Untitled.json").write_text(json.dumps(saved))

    def run(self, dock, program):
        self.running.write_text(json.dumps({"dock": dock, "program": program}))

    def program(self):
        return json.loads(self.running.read_text())["program"]


@pytest.fixture
def obs(tmp_path, monkeypatch, python_tool):
    obs = Obs(tmp_path)
    (tmp_path / "bin").mkdir()
    (tmp_path / "client").mkdir()
    (tmp_path / "client" / "obsws_python.py").write_text(OBS_CLIENT)
    python_tool(tmp_path / "bin" / "security", "print('stand-in-password')")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setenv("PYTHONPATH", str(tmp_path / "client"))
    monkeypatch.setenv("OBS_OPEN", str(obs.running))
    return obs


@pytest.fixture
def talon(load_plugin, talon_settings, spoken_forms):
    """Load the broadcast commands; returns them and the scene state they share."""
    talon_settings.set("user.mode_indicator_obs_python", sys.executable)

    def load():
        commands = load_plugin("plugin.obs.obs_scene_commands")
        return commands.Actions, load_plugin("plugin.obs.obs_scene_state")

    return load


def test_a_switch_while_obs_is_closed_says_why_and_works_once_obs_is_open(
    obs, talon, capsys
):
    say, scenes = talon()
    scenes.on_ready()
    assert scenes.get_current_scene() == "[1080p] Starting Soon"  # the saved file's

    say.obs_switch_scene("[1080p] Webcam")

    assert capsys.readouterr().out.splitlines() == [
        "OBS scenes: could not switch to '[1080p] Webcam': "
        + "ConnectionRefusedError: [Errno 61] Connection refused"
    ]
    assert scenes.get_current_scene() == "[1080p] Starting Soon"

    obs.run(dock=SCENES, program="[1080p] Starting Soon")
    say.obs_switch_scene("[1080p] Webcam")

    assert obs.program() == "[1080p] Webcam"
    assert scenes.get_current_scene() == "[1080p] Webcam"
    assert capsys.readouterr().out == ""


def test_a_scene_obs_no_longer_has_logs_obs_reason_and_keeps_its_scene(
    obs, talon, capsys
):
    obs.run(dock=SCENES, program="[1080p] Webcam")
    say, scenes = talon()
    scenes.on_ready()
    # Renamed in OBS after Talon read the list, so the spoken name is the old one.
    obs.run(dock=[*SCENES[:2], "[1080p] Screen + Side"], program="[1080p] Webcam")

    say.obs_switch_scene("[1080p] Screen + Side (Private)")

    said = capsys.readouterr().out.splitlines()
    assert len(said) == 1
    assert said[0].startswith(
        "OBS scenes: could not switch to '[1080p] Screen + Side (Private)': "
    )
    assert said[0].endswith(
        "Request SetCurrentProgramScene returned code 600. With message: No source was"
        + " found by the name of `[1080p] Screen + Side (Private)` within the canvas `Main`."
    )
    assert scenes.get_current_scene() == "[1080p] Webcam"
