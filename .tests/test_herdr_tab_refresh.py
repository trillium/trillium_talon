"""The herdr tab-name cron tick: it starts every machine's `herdr tab list` and
returns, and the spoken list is rebuilt from the answers a moment later.

Talon's log showed this tick holding Talon's cron thread for seconds whenever a
herdr machine was slow or unreachable ("[watchdog] Cron.interval" stalls inside
herdr_tabs.refresh_all: 735 in a day on one Mac, 4,349 on another), which delays
every other cron job. subprocess.run is a stand-in; no real herdr runs."""

import importlib
import json
import subprocess
import sys
import threading
import types
from concurrent.futures import wait
from pathlib import Path

import pytest
import talon

_DIR = Path(__file__).resolve().parent.parent / "plugin" / "recall"
_PKG = "recall_refresh_under_test"
_pkg = types.ModuleType(_PKG)
_pkg.__path__ = [str(_DIR)]
sys.modules[_PKG] = _pkg
ht = importlib.import_module(f"{_PKG}.herdr_tabs")
voice = importlib.import_module(f"{_PKG}.herdr_tab_voice")

LOCAL = [{"label": "💎💎 Fixer", "tab_id": "wY5:t8F", "workspace_id": "wY5"}]
MINI0 = [{"label": "💎0️⃣ Zephyr", "tab_id": "wK:t2", "workspace_id": "wK"}]
HOSTS = ["mini0"]


class Run:
    """`herdr tab list` per machine; a remote leg waits for `release`, the way an
    unreachable machine holds its call until herdr_tabs.TIMEOUT."""

    def __init__(self):
        self.release = threading.Event()

    def __call__(self, argv, **kw):
        if "--machine" in argv:
            self.release.wait(10)
        tabs = MINI0 if "--machine" in argv else LOCAL
        out = json.dumps({"result": {"tabs": tabs}})
        return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")


@pytest.fixture
def run(monkeypatch, talon_actions, tmp_path):
    monkeypatch.setattr(ht, "FEED_PATH", str(tmp_path / "absent.json"))
    ht._cache.clear()
    ht._misses.clear()
    stand_in = Run()
    monkeypatch.setattr(ht.subprocess, "run", stand_in)
    monkeypatch.setattr(ht, "HOSTS", HOSTS)
    talon_actions.register_test_action(
        "user", "create_spoken_forms_from_map", lambda m, **kw: dict(m)
    )
    yield stand_in
    stand_in.release.set()
    wait(ht.start_refresh(HOSTS))


def test_cron_tick_returns_while_a_machine_is_still_answering(run):
    hang_guard = threading.Timer(5, run.release.set)
    hang_guard.start()
    try:
        voice.refresh_names()
        returned_while_mini0_answered = not run.release.is_set()
    finally:
        hang_guard.cancel()
    assert returned_while_mini0_answered


def test_tick_rebuilds_the_spoken_list_from_the_answers(run):
    run.release.set()
    jobs_before = list(talon.cron._jobs)
    voice.refresh_names()
    wait(ht.start_refresh(HOSTS))
    rebuild = [job for job in talon.cron._jobs if job not in jobs_before]
    assert [job["type"] for job in rebuild] == ["after"]
    talon.cron.trigger(rebuild[0]["id"])
    assert set(voice.ctx.lists["self.herdr_tab_names"]) == {"Fixer", "Zephyr"}
