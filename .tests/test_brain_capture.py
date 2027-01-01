"""Saying "brain <thought>" saves the thought, and "Captured." is spoken only once it is saved.

Source: on a Mac whose idea-store wrapper is named `ideas`, "brain" ran `idea`, which is
not installed there. The plugin still said "Captured." and entered brain mode, so the
thought and everything said for the next 90 seconds were lost.

Each test gives the plugin a folder of stand-in tools as its whole PATH: the real wrappers
would file ideas in the real store, and the real speak would talk aloud.
"""

import json
import subprocess

import pytest

THOUGHT = "a lamp that follows the sun"
IDEA_ID = "idea-7k2"

# Answers as `bd q` does, with the new idea's ID alone, and notes each command line.
SAVING_STORE = f"""\
import json, sys
from pathlib import Path

with Path(__file__).with_suffix(".calls").open("a") as calls:
    calls.write(json.dumps(sys.argv[1:]) + "\\n")
print({IDEA_ID!r})
"""

# The refusal the store wrappers print when their bd is the wrong version.
REFUSING_STORE = """\
import sys

sys.stderr.write("bead: bd is '1.3.3 (a91c0e2)', wanted '1.3.4 (d276bd216)'; refusing (run bead-doctor)\\n")
sys.exit(78)
"""


@pytest.fixture
def tools(tmp_path):
    folder = tmp_path / "bin"
    folder.mkdir()
    return folder


@pytest.fixture
def brain(tools, tmp_path, load_plugin, talon_actions, talon_cron, monkeypatch):
    talon_actions.register_test_action("user", "mode_indicator_set_color", str)
    talon_actions.register_test_action(
        "user", "mode_indicator_clear_color", lambda: None
    )
    plugin = load_plugin("trillium.plugin.brain.brain")
    # The plugin's PATH also names fixed folders, which on a configured Mac hold the
    # real idea-store wrappers; the test's folder is the only place a program is found.
    monkeypatch.setitem(plugin._env, "PATH", str(tools))
    speak = tmp_path / "speak"
    speak.write_text("#!/bin/sh\n")
    speak.chmod(0o755)
    monkeypatch.setattr(plugin, "SPEAK", str(speak))
    return plugin


@pytest.fixture
def started(monkeypatch):
    """The command line of each program the plugin starts, found or not."""
    programs = []
    running = []
    real_popen = subprocess.Popen

    def start(argv, **kwargs):
        programs.append(list(argv))
        process = real_popen(argv, **kwargs)
        running.append(process)
        return process

    monkeypatch.setattr(subprocess, "Popen", start)
    yield programs
    for process in running:
        process.wait()


def spoken(brain, programs):
    return [argv[2] for argv in programs if argv[0] == brain.SPEAK]


@pytest.fixture
def store(tools, python_tool):
    """Install a saving `ideas`; call it for the command lines it was run with."""
    python_tool(tools / "ideas", SAVING_STORE)
    calls = tools / "ideas.calls"

    def read():
        if not calls.exists():
            return []
        return [json.loads(line) for line in calls.read_text().splitlines()]

    return read


def test_brain_saves_the_thought_through_ideas_and_says_captured(brain, store, started):
    brain.Actions.brain_capture(THOUGHT)

    assert store() == [["q", THOUGHT, "-l", "brain", "-t", "task"]]
    assert spoken(brain, started) == ["Captured."]


def test_words_said_after_capture_join_the_saved_idea(brain, store, started):
    brain.Actions.brain_capture(THOUGHT)
    brain.Actions.brain_append("and folds flat at night")

    assert store()[1:] == [
        ["update", IDEA_ID, "--append-notes", "and folds flat at night"]
    ]


def test_brain_says_not_saved_when_no_idea_store_command_is_installed(brain, started):
    brain.Actions.brain_capture(THOUGHT)

    assert spoken(brain, started) == ["Not saved."]
    assert "user.brain_mode" not in brain.ctx.tags


def test_brain_says_not_saved_when_the_store_refuses(
    brain, tools, python_tool, started
):
    python_tool(tools / "ideas", REFUSING_STORE)

    brain.Actions.brain_capture(THOUGHT)

    assert spoken(brain, started) == ["Not saved."]
    assert "user.brain_mode" not in brain.ctx.tags


def test_a_store_that_hangs_leaves_the_thought_out_of_the_log(
    brain, started, monkeypatch, capsys
):
    """Source: a privacy fix. Under Talon, print goes to talon.log, and Python's timeout
    error quotes the command line, which holds the thought."""

    def hang(argv, timeout, **kwargs):
        raise subprocess.TimeoutExpired(argv, timeout)

    monkeypatch.setattr(subprocess, "run", hang)

    brain.Actions.brain_capture(THOUGHT)

    assert spoken(brain, started) == ["Not saved."]
    log = capsys.readouterr().out
    assert "timed out after 10 s" in log
    assert THOUGHT not in log
