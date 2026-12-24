"""plugin/obs/obs_scene_state.py: which scenes the broadcast list, its letters and its
spoken names hold.

Intent: they are the scenes of the collection OBS has open, whatever that collection's
file is called. The module used to read one file, Untitled.json, so on a computer whose
OBS had moved on to another file the list kept 7 scenes while OBS had 13. And saying
"broadcast" and a scene's name switches to it, also when the name holds brackets,
digits or symbols: Talon drops a list entry that holds anything but words, which was
every scene on that computer but one.

The settings lines and the shape of the scene files are from that computer's OBS 32,
where both files hold the name "Untitled". A letter is a place in get_scenes(). The
stand-in obsws_python answers as obs-websocket 5 does, bottom of the dock first, and
`security` is a stand-in too, so no test reads a real keychain.
"""

import json
import re
import sys

import pytest

OBS_CLIENT = """\
import json, os, types
class ReqClient:
    def __init__(self, host, port, password, timeout):
        if not os.path.exists(os.environ["OBS_OPEN"]):
            raise ConnectionRefusedError(61, "Connection refused")
    def get_scene_list(self):
        with open(os.environ["OBS_OPEN"]) as f:
            dock, current = json.load(f)
        scenes = [{"sceneIndex": i, "sceneName": n} for i, n in enumerate(dock[::-1])]
        return types.SimpleNamespace(scenes=scenes, current_program_scene_name=current)
"""


class Obs:
    """A home folder with OBS's files in it, and an OBS that may be running."""

    def __init__(self, root):
        self.config = root / "Library" / "Application Support" / "obs-studio"
        self.running = root / "running.json"
        (self.config / "basic" / "scenes").mkdir(parents=True)

    def save(self, file_name, scenes):
        sources = [{"name": n, "id": "scene", "versioned_id": "scene"} for n in scenes]
        mic = "coreaudio_input_capture"
        sources.insert(1, {"name": "Mic", "id": mic, "versioned_id": mic})
        data = {"name": "Untitled", "current_scene": scenes[0], "sources": sources}
        path = self.config / "basic" / "scenes" / file_name
        path.write_text(json.dumps(data))

    def record_open(self, file_name):
        (self.config / "user.ini").write_text(
            "[General]\nFirstRun=true\n\n[Basic]\nProfile=Live Stream\n"
            + "ProfileDir=Live_Stream\nSceneCollection=Untitled\n"
            + f"SceneCollectionFile={file_name}\nConfigOnNewProfile=false\n"
        )

    def run(self, dock, current):
        self.running.write_text(json.dumps([dock, current]))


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
def spoken_forms(load_plugin, talon_actions, monkeypatch, tmp_path):
    """The repo's own spoken-form actions, loaded as at a Talon start. The actions they
    register and the settings files they write go when the test ends."""
    registered = talon_actions.registered_actions["module"]
    monkeypatch.setitem(registered, "user", dict(registered.get("user", {})))
    user_settings = load_plugin("core.user_settings")
    for folder in ("SETTINGS_DIR", "PRIVATE_DIR"):
        (tmp_path / folder).mkdir()
        monkeypatch.setattr(user_settings, folder, tmp_path / folder)
    load_plugin("core.create_spoken_forms")


@pytest.fixture
def load_module(load_plugin, talon_settings, spoken_forms):
    talon_settings.set("user.mode_indicator_obs_python", sys.executable)
    return lambda: load_plugin("plugin.obs.obs_scene_state")


# OBS 31 and later record the extension; settings carried over from before do not.
@pytest.mark.parametrize("recorded", ["Live Stream.json", "Live Stream"])
def test_with_obs_closed_the_list_is_the_file_obs_last_had_open(
    obs, load_module, recorded
):
    obs.save("Untitled.json", ["[1080p] Webcam", "[1080p] Starting Soon"])
    obs.save(
        "Live Stream.json",
        ["[1080p] Webcam", "[1080p] Starting Soon", "[1080p] Chat + Cam"],
    )
    obs.record_open(recorded)
    module = load_module()

    module.on_ready()

    assert module.get_scenes() == [
        "[1080p] Webcam",
        "[1080p] Starting Soon",
        "[1080p] Chat + Cam",
    ]
    assert set(module.ctx.lists["user.obs_scene_names"].values()) == {
        "[1080p] Webcam",
        "[1080p] Starting Soon",
        "[1080p] Chat + Cam",
    }


def test_a_collection_switched_in_the_running_obs_replaces_the_list(obs, load_module):
    # OBS writes user.ini when it quits, so the file still names the collection before.
    obs.save("Live Stream.json", ["[1080p] Webcam", "[1080p] Starting Soon"])
    obs.record_open("Live Stream.json")
    module = load_module()
    module.on_ready()

    obs.run(dock=["Recording", "Recording Close-up"], current="Recording Close-up")
    module.load_scenes()

    assert module.get_scenes() == ["Recording", "Recording Close-up"]
    assert module.get_current_scene() == "Recording Close-up"


def test_scenes_keep_their_letters_when_obs_adds_and_moves_scenes(obs, load_module):
    obs.save(
        "Live Stream.json",
        ["[1080p] Webcam", "[1080p] Starting Soon", "[1080p] Screen Share"],
    )
    obs.record_open("Live Stream.json")
    obs.run(
        dock=[
            "[1080p] Screen Share",
            "[1080p] Chat + Cam",  # added since OBS last saved the file
            "[1080p] Webcam",
            "[1080p] Starting Soon",
        ],
        current="[1080p] Webcam",
    )
    module = load_module()

    module.on_ready()

    assert module.get_scenes() == [
        "[1080p] Webcam",
        "[1080p] Starting Soon",
        "[1080p] Screen Share",
        "[1080p] Chat + Cam",
    ]


# A streaming Mac's two collections: the 13 scenes of Live Stream.json, in the order of
# its file, and youtube-recording.json's one. Each name is paired with words a person
# would say for it, the bracketed resolution included.
LIVE_STREAM = {
    "[1080p] Webcam": "ten eighty p webcam",
    "[1080p] Starting Soon": "ten eighty p starting soon",
    "[1080p] Stream Ending": "ten eighty p stream ending",
    "[UW1440] Ultrawide Rec": "U W fourteen forty ultrawide rec",
    "[UW1440] All Sources": "U W fourteen forty all sources",
    "[1080p] Screen Share": "ten eighty p screen share",
    "[1080p] Screen + Side": "ten eighty p screen plus side",
    "Screen Pixel Pipe": "screen pixel pipe",
    "[1080p] Screen + Side (Private)": "ten eighty p screen plus side private",
    "[1080p] Screen + Side (Muted)": "ten eighty p screen plus side muted",
    "[1080p] Chat + Cam": "ten eighty p chat plus cam",
    "[1080p] Displayd UI": "ten eighty p displayd U I",
    "[1080p] Screen + Side (Private, No Cam)": (
        "ten eighty p screen plus side private no cam"
    ),
}
YOUTUBE_RECORDING = {"Screen + Face [WIDE]": "screen plus face wide"}


@pytest.mark.parametrize(
    ("file_name", "collection"),
    [("Live Stream.json", LIVE_STREAM), ("youtube-recording.json", YOUTUBE_RECORDING)],
)
def test_each_scene_is_said_by_its_name_whatever_characters_it_holds(
    obs, load_module, file_name, collection
):
    obs.save(file_name, list(collection))
    obs.record_open(file_name)
    module = load_module()

    module.on_ready()

    spoken = module.ctx.lists["user.obs_scene_names"]
    unsayable = [form for form in spoken if not re.fullmatch(r"[A-Za-z ]+", form)]
    assert unsayable == []
    assert {name: spoken.get(said) for name, said in collection.items()} == {
        name: name for name in collection
    }
