"""Shared pytest fixtures for Talon plugin testing.

These fixtures provide common test setup patterns for:
- Action registration and cleanup
- Canvas/drawing testing
- Settings management
- Screen/window geometry
- Parrot noise simulation
- Stand-in tools that run a Python body as a child process
- Fresh copies of plugin files whose imports cross top-level folders

The session hooks at the bottom keep the checkout as the run found it: settings
files that community modules write on import go to a temporary folder, and a run
that still leaves new or changed files in the checkout fails, naming them.

Usage in tests:
    def test_my_feature(talon_actions, mock_canvas):
        talon_actions.register("user", "my_action", lambda: "result")
        # ... test code ...
"""

import importlib
import json
import shlex
import shutil
import subprocess
import sys
import tempfile
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def voice_tail(tmp_path, monkeypatch):
    """Every test's voice activity tail is its own folder, never the real home's."""
    from trillium.voice_activity import tail

    directory = tmp_path / "voice-activity"
    monkeypatch.setattr(tail, "DEFAULT_DIR", directory)
    return directory


@pytest.fixture(autouse=True)
def talon_recordings(tmp_path, monkeypatch):
    """Every test's repeat, reverse and command history logs go to its own folder,
    never the real home's `~/.talon/recordings`.

    The folder is not created here, because some tests check that `tmp_path` holds only
    their own files. The history writer drops its line when the folder is missing, so a
    test that reads the history creates it first.
    """
    from trillium.core.on_phrase.command_logger import command_logger
    from trillium.plugin.repeater import parrot_logger

    directory = tmp_path / "talon-recordings"
    history = directory / "command_history.jsonl"
    monkeypatch.setattr(command_logger, "COMMANDS_JSONL", history)
    monkeypatch.setattr(
        command_logger, "COMMANDS_RECORDINGS_DIR", directory / "commands"
    )
    monkeypatch.setattr(parrot_logger, "PARROT_RECORDINGS_DIR", directory / "parrot")
    return directory


@pytest.fixture
def counted_sounds(voice_tail):
    """Call it for the `(sound, did)` pairs the tail holds, oldest first."""

    def read():
        return [
            (line["sound"], line["did"])
            for path in sorted(voice_tail.glob("events-*.jsonl"))
            for line in map(json.loads, path.read_text().splitlines())
            if line["kind"] == "sound"
        ]

    return read


@pytest.fixture
def talon_actions():
    """Provide a clean action registry for each test.

    Actions registered via this fixture are automatically cleaned up.
    Module-level actions (from imported talon code) persist.

    Usage:
        def test_foo(talon_actions):
            talon_actions.register("user", "do_thing", mock_fn)
            result = talon.actions.user.do_thing()
    """
    import talon

    talon.actions.reset_test_actions()
    yield talon.actions
    talon.actions.reset_test_actions()


@pytest.fixture
def talon_settings():
    """Provide clean settings for each test.

    Usage:
        def test_foo(talon_settings):
            talon_settings.set("user.my_setting", 42)
            assert talon.settings.get("user.my_setting") == 42
    """
    import talon

    talon.Settings.reset()
    yield talon.settings
    talon.Settings.reset()


@pytest.fixture
def mock_canvas():
    """Provide a mock Skia canvas that records draw operations.

    Usage:
        def test_drawing(mock_canvas):
            my_draw_function(mock_canvas)
            assert len(mock_canvas.circles()) == 3
            assert mock_canvas.texts()[0][3] == "Hello"
    """
    from talon.skia.canvas import Canvas

    return Canvas()


@pytest.fixture
def mock_paint():
    """Provide a fresh Skia Paint object.

    Usage:
        def test_paint(mock_paint):
            mock_paint.color = "ff0000ff"
            mock_paint.style = mock_paint.Style.STROKE
    """
    from talon.skia import Paint

    return Paint()


@pytest.fixture
def screen_rect():
    """Standard 1920x1080 screen rectangle."""
    return (0, 0, 1920, 1080)


@pytest.fixture
def mock_screen():
    """Provide a mock Screen object.

    Usage:
        def test_overlay(mock_screen):
            canvas = Canvas.from_screen(mock_screen)
    """
    from talon.screen import Screen

    return Screen(0, 0, 1920, 1080)


@pytest.fixture
def talon_cron():
    """Provide clean cron (timer) state for each test.

    Usage:
        def test_timer(talon_cron):
            job = talon_cron.interval("500ms", my_callback)
            talon_cron.trigger(job)  # fire it manually
    """
    import talon

    talon.Cron.reset()
    yield talon.cron
    talon.Cron.reset()


@pytest.fixture
def talon_clip():
    """Provide clean clipboard state for each test.

    Usage:
        def test_clipboard(talon_clip):
            talon_clip.set_text("hello")
            assert talon_clip.text() == "hello"
    """
    import talon

    talon.Clip.clear()
    yield talon.clip
    talon.Clip.clear()


@pytest.fixture
def talon_noise():
    """Provide clean noise detection state.

    Usage:
        def test_hiss(talon_noise):
            callback = Mock()
            talon_noise.register("hiss", callback)
            talon_noise.simulate("hiss")
            callback.assert_called_once()
    """
    import talon

    talon.Noise.reset()
    yield talon.noise
    talon.Noise.reset()


@pytest.fixture
def parrot_system():
    """Provide a ParrotSystem for testing noise handlers.

    Usage:
        def test_parrot(parrot_system):
            handler = MyParrotHandler()
            parrot_system.set_delegate(handler)
            parrot_system.enable()
            parrot_system.simulate_noise("pop")
    """
    from talon.experimental.parrot import ParrotSystem

    return ParrotSystem()


@pytest.fixture
def python_tool():
    """Make an executable at `path` that runs the Python source `body` with this
    test's own interpreter, passing on its arguments and stdin.

    The file is a /bin/sh launcher, never a `#!<sys.executable>` line: the kernel ends a
    shebang's interpreter path at its first space, so an interpreter under a folder such
    as macOS's "Application Support" cannot start the script (macOS answers EACCES).
    The launcher's `exec` makes the Python body the launched process itself, so a
    runner's kill reaches it and leaves no orphan.

    Usage:
        def test_runner(tmp_path, python_tool):
            tool = python_tool(tmp_path / "fake-tool", "print('{}')")
    """

    def make(path, body):
        source = path.with_name(path.name + ".py")
        source.write_text(body)
        path.write_text(
            f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(source))} "$@"\n'
        )
        path.chmod(0o755)
        return str(path)

    return make


@pytest.fixture
def log(capfd, caplog):
    """Call it for everything printed or logged so far, in lower case.

    Under Talon, all of it goes to talon.log.

    Usage:
        def test_quiet(log):
            say_something("Dana")
            assert "dana" not in log()
    """
    caplog.set_level(0)

    def read():
        captured = capfd.readouterr()
        return (captured.out + captured.err + caplog.text).lower()

    return read


@pytest.fixture
def load_plugin(monkeypatch):
    """Load fresh copies of plugin files by their dotted path from the repo root.

    The repo is loaded as a package, because an import such as `....plugin.obs` climbs
    out of `trillium/`, which a file loaded by its path cannot do. Files loaded in one
    test share what they import, as in one Talon start.

    Usage:
        def test_scenes(load_plugin):
            obs = load_plugin("plugin.obs.obs_scene_state")
    """
    import talon

    name = "repo_under_test"
    package = types.ModuleType(name)
    package.__path__ = [str(REPO)]
    monkeypatch.setitem(sys.modules, name, package)
    # A fresh copy's actions replace those of the copy other test files imported once,
    # which would leave every later test calling a module this fixture has unloaded.
    registered = talon.actions.registered_actions["module"]
    before = {space: dict(actions) for space, actions in registered.items()}
    yield lambda path: importlib.import_module(f"{name}.{path}")
    for space, actions in before.items():
        registered[space].update(actions)
    for loaded in [m for m in sys.modules if m.startswith(f"{name}.")]:
        del sys.modules[loaded]


_STATUS_BEFORE = pytest.StashKey[frozenset[str] | None]()
_LEFT_IN_CHECKOUT = pytest.StashKey[list[str]]()
_SETTINGS_TMP = pytest.StashKey[Path]()


def _checkout_status() -> frozenset[str] | None:
    """The checkout's `git status` entries, or None where git cannot read one."""
    try:
        result = subprocess.run(
            ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"],
            cwd=REPO,
            capture_output=True,
            text=True,
        )
    except OSError:
        return None
    if result.returncode != 0:
        return None
    return frozenset(entry for entry in result.stdout.split("\0") if entry)


def pytest_sessionstart(session):
    # Taken before collection, because importing a test module can write files:
    # core/keys/symbols.py writes settings/symbols.csv when it is imported.
    session.stash[_STATUS_BEFORE] = _checkout_status()

    # core/user_settings.py writes each tracked CSV's default rows into the checkout's
    # own settings/ and private/ folders when a module using it is imported. The
    # Resource stub never reads those files back, so pointing both folders at a
    # temporary one changes nothing a test sees. Importing the module still creates an
    # empty private/ folder, which .gitignore covers.
    import core.user_settings

    settings_tmp = Path(tempfile.mkdtemp(prefix="talon-tests-settings-"))
    session.stash[_SETTINGS_TMP] = settings_tmp
    for name in ("settings", "private"):
        (settings_tmp / name).mkdir()
    core.user_settings.SETTINGS_DIR = settings_tmp / "settings"
    core.user_settings.PRIVATE_DIR = settings_tmp / "private"


def pytest_sessionfinish(session):
    shutil.rmtree(session.stash[_SETTINGS_TMP], ignore_errors=True)
    before = session.stash[_STATUS_BEFORE]
    after = _checkout_status()
    if before is None or after is None:
        return
    left = sorted(after - before)
    session.config.stash[_LEFT_IN_CHECKOUT] = left
    if left and session.exitstatus == pytest.ExitCode.OK:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_terminal_summary(terminalreporter, config):
    left = config.stash.get(_LEFT_IN_CHECKOUT, [])
    if not left:
        return
    terminalreporter.section("files the test run left in the checkout", red=True)
    for entry in left:
        terminalreporter.write_line(entry, red=True)
    terminalreporter.write_line(
        "The test run wrote into the working tree; write test files under tmp_path instead.",
        red=True,
    )
