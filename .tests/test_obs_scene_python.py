"""Which Python the broadcast commands and the mode bar ask OBS with.

Intent: both work on any Mac that runs OBS, whichever Python on it has the obsws-python
client, and a Mac without OBS logs no OBS error at every boot. The broadcast commands
used to name one person's pyenv folder, which exists on one Mac. The mode bar took the
python3 on PATH, so where that one lacks the client it never showed a stream or a
recording and logged nothing, while starting a Python every 2 s, OBS open or not.

The stand-in Pythons run the modules' real scripts. One that "has the client" finds a
stand-in obsws_python, which writes down each request; `security` is a stand-in too, so
no test reads a real keychain. The scene names are from a real OBS scene collection.
"""

import json
import socket
import sys
import sysconfig
import threading
import types
import venv
from pathlib import Path

import pytest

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
    def get_scene_list(self):
        names = ["[1080p] Webcam", "[1080p] Starting Soon"]
        return types.SimpleNamespace(
            scenes=[{"sceneName": n} for n in names],
            current_program_scene_name="[1080p] Webcam",
        )
    def get_stream_status(self):
        return types.SimpleNamespace(output_active=False)
    def get_record_status(self):
        return types.SimpleNamespace(output_active=True)
    def set_current_program_scene(self, name):
        note(f"switch {name}")
    def start_record(self):
        note("start_record")
"""

# -S leaves out the packages installed for the Python running the tests. That Python may
# have the real obsws_python, which a stand-in without the client would then import.
RUN_PYTHON = """\
import os, sys
with open(os.environ["PYTHONS_RUN"], "a") as f:
    f.write({name!r} + "\\n")
env = {{**os.environ, "PYTHONPATH": {client!r}}}
os.execve(sys.executable, [sys.executable, "-S", *sys.argv[1:]], env)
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
def load(load_plugin, monkeypatch):
    def load(name, installed_pythons=()):
        # The computer running the tests may have a Homebrew Python of its own.
        search = load_plugin("plugin.obs.obs_python")
        monkeypatch.setattr(search, "_INSTALLED_PYTHONS", installed_pythons)
        return load_plugin(name)

    return load


@pytest.fixture
def load_module(load, spoken_forms):
    return lambda **kw: load("plugin.obs.obs_scene_state", **kw)


class OneTick(threading.Event):
    """Ends the poll worker's loop where it would sleep until its next tick."""

    def wait(self, timeout=None):
        self.set()
        return True


@pytest.fixture
def obs_port():
    """OBS's websocket port on this Mac: connections are refused until it listens."""
    with socket.socket() as port:
        port.bind(("127.0.0.1", 0))
        yield port


@pytest.fixture
def poll_mode_bar(load, obs_port, monkeypatch):
    """Run one OBS poll of the mode bar's worker and return what the bar then shows."""

    def poll():
        bar = load("trillium.plugin.mode_indicator.mode_indicator_state")
        monkeypatch.setattr(bar, "_OBS_ADDRESS", obs_port.getsockname())
        bar._stop = OneTick()
        bar._worker_loop(post=lambda job: job())
        shown = bar.snapshot()
        return shown["obs_streaming"], shown["obs_recording"], shown["obs_scene"]

    return poll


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


def test_the_client_installed_for_the_python_running_the_tests_is_not_found(
    mac, load_module, monkeypatch, capsys
):
    # Intent: these tests pass whichever Pythons the computer has. CI's Python has no
    # client, so this one runs the stand-ins with a Python that does.
    env = mac.root / "venv"
    venv.create(env, symlinks=True)
    site = Path(sysconfig.get_path("purelib", "venv", {"base": str(env)}))
    (site / "obsws_python.py").write_text(OBS_CLIENT)
    monkeypatch.setattr(sys, "executable", str(env / "bin" / "python"))
    mac.add_python(mac.bin / "python3", client=False)

    load_module().start_recording()

    assert mac.lines(mac.requests) == []
    assert "install obsws-python" in capsys.readouterr().out


def test_a_mac_without_obs_logs_nothing_at_boot(mac, load_module, capsys):
    mac.add_python(mac.bin / "python3", client=False)
    obs = load_module()

    obs.on_ready()

    assert capsys.readouterr().out == ""
    assert mac.lines(mac.pythons_run) == []


def test_the_mode_bar_shows_a_recording_with_the_python_the_commands_found(
    mac, load_module, poll_mode_bar, obs_port
):
    obs_port.listen()
    mac.add_python(mac.bin / "python3", client=False)
    good = mac.add_pyenv("3.13.1", client=True)
    load_module().start_recording()
    before = len(mac.lines(mac.pythons_run))

    assert poll_mode_bar() == (False, True, "[1080p] Webcam")

    # The command's search is reused: the poll starts one Python, not each of them.
    assert mac.lines(mac.pythons_run)[before:] == [good]


def test_the_mode_bar_says_once_that_no_python_has_the_client_and_looks_again(
    mac, load, poll_mode_bar, obs_port, monkeypatch, capsys
):
    obs_port.listen()
    python = mac.add_python(mac.bin / "python3", client=False)
    bar = load("trillium.plugin.mode_indicator.mode_indicator_state")
    clock = types.SimpleNamespace(now=1000.0)
    monkeypatch.setattr(bar, "time", types.SimpleNamespace(monotonic=lambda: clock.now))

    for _ in range(3):
        assert poll_mode_bar() == (False, False, "")
        clock.now += 2
    assert mac.lines(mac.pythons_run) == [python]  # searched once, not at each poll

    clock.now += 60
    poll_mode_bar()
    assert mac.lines(mac.pythons_run) == [python, python]
    said = capsys.readouterr().out.splitlines()
    assert len(said) == 1
    assert "install obsws-python" in said[0]

    mac.add_python(mac.bin / "python3", client=True)
    clock.now += 60
    assert poll_mode_bar() == (False, True, "[1080p] Webcam")


def test_the_mode_bar_starts_no_python_until_obs_is_open(
    mac, poll_mode_bar, obs_port, capsys
):
    mac.add_python(mac.bin / "python3", client=True)

    assert poll_mode_bar() == (False, False, "")
    assert mac.lines(mac.pythons_run) == []
    assert capsys.readouterr().out == ""

    obs_port.listen()
    assert poll_mode_bar() == (False, True, "[1080p] Webcam")
