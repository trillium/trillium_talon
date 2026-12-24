"""The composer focus poll: it turns the composer's voice tag on while the composer
overlay is the focused herdr pane, and runs herdr only while that overlay is open.

A Mac was found starting `herdr pane current` 3.3 times a second for two months,
because a composer that herdr had closed left its focused_pane_id file behind.

`subprocess.run` is a stand-in for the herdr CLI. Its answers are herdr 0.9.5's own,
read from an isolated server running the composer plugin, with the process id
replaced by that of a real child process standing for the composer."""

import json
import os
import subprocess

import pytest

from trillium.plugin.herder import composer_cursorless as composer

COMPOSER_PANE = "w1:p5"
OTHER_PANE = "w2:p1"
PYTHON = "/opt/homebrew/Frameworks/Python.framework/Versions/3.15/Resources/Python.app/Contents/MacOS/Python"


def process_info(pid, argv, name):
    process = {
        "argv": argv,
        "argv0": argv[0].rsplit("/", 1)[-1].lstrip("-"),
        "cmdline": " ".join(argv),
        "cwd": "/Users/someone/code/herdr-hello-panel",
        "name": name,
        "pid": pid,
    }
    info = {
        "foreground_process_group_id": pid,
        "foreground_processes": [process],
        "pane_id": COMPOSER_PANE,
        "shell_pid": pid,
    }
    return {
        "id": "cli:pane:process_info",
        "result": {"process_info": info, "type": "pane_process_info"},
    }


class Herdr:
    def __init__(self, sentinel):
        self.sentinel = sentinel
        self.runs = []
        self.focused = OTHER_PANE
        self.in_pane = None
        self.timeouts = 0
        self.children = []

    def open_composer(self):
        child = subprocess.Popen(["sleep", "60"])
        self.children.append(child)
        self.in_pane = process_info(child.pid, [PYTHON, "composer.py"], "Python")
        self.focused = COMPOSER_PANE
        self.write_sentinel()
        return child

    def write_sentinel(self):
        self.sentinel.write_text(COMPOSER_PANE)
        written = len(self.children) + 1_793_055_258
        os.utime(self.sentinel, (written, written))

    def close_pane(self):
        """herdr closing the pane: the composer is killed and its file stays."""
        self.children[-1].kill()
        self.children[-1].wait()
        self.in_pane = None
        self.focused = OTHER_PANE

    def __call__(self, argv, **kwargs):
        self.runs.append(argv[1:3])
        if self.timeouts:
            self.timeouts -= 1
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        if argv[1:3] == ["pane", "current"]:
            pane = {"focused": True, "pane_id": self.focused}
            answer = {"id": "cli:pane:current", "result": {"pane": pane}}
        elif argv[1:] == ["pane", "process-info", "--pane", COMPOSER_PANE]:
            answer = self.in_pane
        else:
            raise AssertionError(f"unexpected herdr command {argv}")
        if answer is None:
            error = f'{{"error":{{"code":"pane_not_found","message":"pane {COMPOSER_PANE} not found"}}}}'
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr=error)
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(answer))


@pytest.fixture
def herdr(tmp_path, monkeypatch):
    stand_in = Herdr(tmp_path / "focused_pane_id")
    monkeypatch.setattr(composer, "FOCUSED_PANE_PATH", str(stand_in.sentinel))
    monkeypatch.setattr(composer.subprocess, "run", stand_in)
    monkeypatch.setattr(composer, "_looked_up_sentinel", None)
    monkeypatch.setattr(composer, "_composer_pid", None)
    monkeypatch.setattr(composer, "_focus_tag_active", False)
    monkeypatch.setattr(composer._focus_ctx, "tags", [])
    yield stand_in
    for child in stand_in.children:
        child.kill()
        child.wait()


def ticks(count):
    for _ in range(count):
        composer._poll_composer_focus()


def tag_is_on():
    return "user.herdr_composer_focused" in composer._focus_ctx.tags


def test_a_leftover_file_whose_pane_is_gone_costs_one_herdr_run(herdr):
    herdr.write_sentinel()
    ticks(10)
    assert herdr.runs == [["pane", "process-info"]]
    assert not tag_is_on()


def test_a_leftover_file_whose_pane_came_back_as_a_shell_costs_one_herdr_run(herdr):
    herdr.write_sentinel()
    herdr.in_pane = process_info(os.getpid(), ["-sh"], "bash")
    herdr.focused = COMPOSER_PANE
    ticks(10)
    assert herdr.runs == [["pane", "process-info"]]
    assert not tag_is_on()


def test_the_tag_follows_focus_while_the_composer_is_open(herdr):
    herdr.open_composer()
    ticks(1)
    assert tag_is_on()
    herdr.focused = OTHER_PANE
    ticks(1)
    assert not tag_is_on()
    herdr.focused = COMPOSER_PANE
    ticks(1)
    assert tag_is_on()


def test_herdr_closing_the_composer_ends_the_runs_and_the_tag(herdr):
    herdr.open_composer()
    ticks(2)
    assert tag_is_on()
    herdr.close_pane()
    herdr.runs.clear()
    ticks(10)
    assert herdr.runs == []
    assert not tag_is_on()


def test_a_composer_opened_after_a_leftover_file_turns_the_tag_on(herdr):
    herdr.write_sentinel()
    ticks(2)
    herdr.open_composer()
    ticks(1)
    assert tag_is_on()


def test_a_slow_herdr_does_not_give_up_on_an_open_composer(herdr):
    herdr.timeouts = 1
    herdr.open_composer()
    ticks(2)
    assert tag_is_on()
