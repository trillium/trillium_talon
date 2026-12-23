"""plugin/obs/obs_scene_state.py: which Python it asks OBS with.

Intent: the OBS broadcast commands work on any Mac that runs OBS, whichever Python on it
has the obsws-python client, and a Mac without OBS logs no OBS error at every boot. The
module used to name one person's pyenv folder, which exists on one Mac.

The stand-in Pythons run the module's real scripts. One that "has the client" finds a
stand-in obsws_python, which writes down each request; `security` is a stand-in too, so
no test reads a real keychain. The scene names are from a real OBS scene collection.
"""

import importlib.util
import json
from pathlib import Path

import pytest

SRC = Path(__file__).parents[1] / "plugin" / "obs" / "obs_scene_state.py"

OBS_CLIENT = """\
import os, types
def note(line):
    with open(os.environ["OBS_REQUESTS"], "a") as f:
        f.write(line + "\\n")
class ReqClient:
    def __init__(self, host, port, password, timeout):
        note(f"connect {host}:{port} {password}")
    def get_current_program_scene(self):
        return types.SimpleNamespace(scene_name="[1080p] Webcam")
    def set_current_program_scene(self, name):
        note(f"switch {name}")
    def start_record(self):
        note("start_record")
"""

RUN_PYTHON = """\
import os, sys
with open(os.environ["PYTHONS_RUN"], "a") as f:
    f.write({name!r} + "\\n")
env = {{**os.environ, "PYTHONPATH": {client!r}}}
os.execve(sys.executable, [sys.executable, *sys.argv[1:]], env)
"""


class Mac:
    """A computer with its own home folder, PATH and Pythons."""

    def __init__(self, root, python_tool):
        self.root = root
        self.home = root / "home"
        self.bin = root / "bin"
        self.scenes = self.home.joinpath(
            "Library/Application Support/obs-studio/basic/scenes"
        )
        self.requests = root / "requests.txt"
        self.pythons_run = root / "pythons.txt"
        self._python_tool = python_tool
        self.home.mkdir()
        self.bin.mkdir()
        (root / "client").mkdir()
        (root / "client" / "obsws_python.py").write_text(OBS_CLIENT)
        python_tool(self.bin / "security", "print('stand-in-password')")

    def add_python(self, path, *, client):
        path.parent.mkdir(parents=True, exist_ok=True)
        site = str(self.root / "client") if client else ""
        return self._python_tool(path, RUN_PYTHON.format(name=str(path), client=site))

    def add_pyenv(self, version, *, client):
        path = self.home / ".pyenv" / "versions" / version / "bin" / "python3"
        return self.add_python(path, client=client)

    def add_obs(self):
        self.scenes.mkdir(parents=True)
        names = ["[1080p] Starting Soon", "[1080p] Webcam"]
        sources = [{"name": n, "versioned_id": "scene"} for n in names]
        sources.append({"name": "Mic", "versioned_id": "coreaudio_input_capture"})
        data = {"current_scene": "[1080p] Starting Soon", "sources": sources}
        (self.scenes / "Untitled.json").write_text(json.dumps(data))

    def lines(self, path):
        return path.read_text().splitlines() if path.exists() else []


@pytest.fixture
def mac(tmp_path, monkeypatch, python_tool, talon_settings):
    mac = Mac(tmp_path, python_tool)
    monkeypatch.setenv("HOME", str(mac.home))
    monkeypatch.setenv("PATH", str(mac.bin))
    monkeypatch.setenv("OBS_REQUESTS", str(mac.requests))
    monkeypatch.setenv("PYTHONS_RUN", str(mac.pythons_run))
    return mac


@pytest.fixture
def load_module(monkeypatch):
    """Load a fresh copy, as each Talon start does."""

    def load(installed_pythons=()):
        spec = importlib.util.spec_from_file_location("_obs_scene_state_test", SRC)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        # The computer running the tests may have a Homebrew Python of its own.
        monkeypatch.setattr(module, "_INSTALLED_PYTHONS", installed_pythons)
        return module

    return load


def test_the_live_scene_comes_from_the_python_that_has_the_client(mac, load_module):
    # The Mac this worked on: neither PATH's python3 nor the newest pyenv has the client.
    mac.add_obs()
    mac.add_python(mac.bin / "python3", client=False)
    mac.add_pyenv("3.14.0", client=False)
    mac.add_pyenv("3.13.1", client=True)
    obs = load_module()

    obs.on_ready()

    assert obs.get_scenes() == ["[1080p] Starting Soon", "[1080p] Webcam"]
    assert obs.get_current_scene() == "[1080p] Webcam"  # the file says Starting Soon
    assert mac.lines(mac.requests) == ["connect localhost:4455 stand-in-password"]


def test_switching_and_recording_use_that_python_without_searching_again(
    mac, load_module
):
    mac.add_python(mac.bin / "python3", client=False)
    good = mac.add_pyenv("3.13.1", client=True)
    obs = load_module()

    obs.switch_scene("[1080p] Webcam")
    obs.start_recording()

    connect = "connect localhost:4455 stand-in-password"
    assert mac.lines(mac.requests) == [
        connect,
        "switch [1080p] Webcam",
        connect,
        "start_record",
    ]
    # One search tries both, then each request runs only the one that has the client.
    tried = [str(mac.bin / "python3"), good]
    assert mac.lines(mac.pythons_run) == [*tried, good, good]


def test_a_python_in_an_install_folder_off_talons_path_is_found(mac, load_module):
    brew = mac.add_python(mac.root / "homebrew" / "python3", client=True)

    load_module(installed_pythons=(brew,)).start_recording()

    assert mac.lines(mac.requests)[-1] == "start_record"


def test_the_setting_names_the_python_to_use(mac, load_module, talon_settings):
    mac.add_pyenv("3.13.1", client=True)
    chosen = mac.add_python(mac.root / "chosen" / "python3", client=True)
    talon_settings.set("user.mode_indicator_obs_python", chosen)

    load_module().start_recording()

    assert mac.lines(mac.pythons_run) == [chosen]
    assert mac.lines(mac.requests)[-1] == "start_record"


def test_no_python_with_the_client_says_what_to_do_until_one_has_it(
    mac, load_module, capsys
):
    mac.add_python(mac.bin / "python3", client=False)
    obs = load_module()

    obs.switch_scene("[1080p] Webcam")

    said = capsys.readouterr().out
    assert "install obsws-python" in said
    assert "user.mode_indicator_obs_python" in said
    assert obs.get_current_scene() == ""  # nothing switched, so nothing is claimed

    mac.add_python(mac.bin / "python3", client=True)
    obs.switch_scene("[1080p] Webcam")
    assert mac.lines(mac.requests)[-1] == "switch [1080p] Webcam"


def test_a_mac_without_obs_logs_nothing_at_boot(mac, load_module, capsys):
    mac.add_python(mac.bin / "python3", client=False)
    obs = load_module()

    obs.on_ready()

    assert capsys.readouterr().out == ""
    assert mac.lines(mac.pythons_run) == []
