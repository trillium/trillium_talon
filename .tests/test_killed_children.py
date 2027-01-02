"""A child process Talon kills is collected, not dropped while it still runs.

Python logs `ResourceWarning: subprocess N is still running` when a Popen is
freed before its exit was read, and a child is still there for a moment after
kill(). Each test kills a real `sleep 30`.
"""

import gc
import importlib.util
import subprocess
import time
import warnings
import weakref
from pathlib import Path

import pytest

from trillium.herdr_links import links_scan
from trillium.sudo_prompt import authd_log

ROOT = Path(__file__).resolve().parent.parent


class Sleeper(subprocess.Popen):
    """`sleep 30` whatever the argv; a wait with a time limit gives up quickly."""

    def __init__(self, argv, **kw):
        super().__init__(["sleep", "30"], **kw)

    def wait(self, timeout=None):
        return super().wait(timeout and min(timeout, 0.2))


class Children:
    """A popen that keeps only weak references, so a dropped child is freed."""

    def __init__(self):
        self.refs = []

    def __call__(self, argv, **kw):
        proc = Sleeper(argv, **kw)
        self.refs.append(weakref.ref(proc))
        return proc

    @property
    def freed(self):
        gc.collect()
        return bool(self.refs) and all(ref() is None for ref in self.refs)


@pytest.fixture
def children():
    """Fails the test if a child it started was freed while still running."""
    started = Children()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        yield started
        gc.collect()
    assert [str(w.message) for w in caught if w.category is ResourceWarning] == []


def load(*parts):
    path = ROOT.joinpath("trillium", *parts)
    spec = importlib.util.spec_from_file_location(f"{path.stem}_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def tick_until_freed(runner, children):
    deadline = time.monotonic() + 10
    while not children.freed and time.monotonic() < deadline:
        time.sleep(0.02)
        runner.tick()
    assert children.freed, "the killed child was never collected"


def test_links_scan_past_its_time_limit(children, tmp_path):
    runner = links_scan.ScanRunner(popen=children, timeout=0.2, tmp_dir=str(tmp_path))
    runner.enqueue(links_scan.Job("", "t1"))
    runner.tick()
    time.sleep(0.3)
    (result,) = runner.tick()
    assert "timed out" in result.error and not runner.busy
    tick_until_freed(runner, children)


def test_authd_log_read_past_its_time_limit(children):
    reader = authd_log.LogReader(popen=children, timeout=0.2)
    reader.start()
    time.sleep(0.3)
    assert reader.tick() is None and not reader.busy
    tick_until_freed(reader, children)


def test_stopped_playback(children):
    playback = load("core", "sound", "playback.py")
    playback._playback_process = children(["bash"], start_new_session=True)
    playback._kill_process()
    assert children.freed


def test_herdr_scroll_that_does_not_end(children, monkeypatch):
    scroll = load("plugin", "herder", "herder_scroll.py")
    monkeypatch.setattr(scroll, "_pane_dimensions", lambda pane_id: None)
    monkeypatch.setattr(scroll.subprocess, "Popen", children)
    scroll._scroll_burst("w1:p1", "up", 1)
    assert children.freed
