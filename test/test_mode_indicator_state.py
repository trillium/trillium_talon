"""mode_indicator_state: pollers run off the cron thread, state lives outside ~/.talon.

The repo is loaded as a package, since the module imports `....plugin.obs`, with STATE_FILE
and the home folder in tmp_path; no Talon process, no OBS and no real keychain. The worker is
driven with a synchronous `post` so results land deterministically.
"""

import importlib
import json
import sys
import threading
import types
from pathlib import Path

import pytest
import talon

ROOT = Path(__file__).parent.parent
SRC = ROOT / "trillium" / "plugin" / "mode_indicator" / "mode_indicator_state.py"
_PKG = "mode_indicator_repo_under_test"


@pytest.fixture
def load(monkeypatch):
    package = types.ModuleType(_PKG)
    package.__path__ = [str(ROOT)]
    monkeypatch.setitem(sys.modules, _PKG, package)
    yield lambda name: importlib.import_module(f"{_PKG}.{name}")
    for name in [name for name in sys.modules if name.startswith(f"{_PKG}.")]:
        del sys.modules[name]


@pytest.fixture
def mis(tmp_path, monkeypatch, load):
    monkeypatch.setenv("TALON_MODE_INDICATOR_STATE", str(tmp_path / "state" / "s.json"))
    monkeypatch.setenv("HOME", str(tmp_path))
    mod = load("trillium.plugin.mode_indicator.mode_indicator_state")
    mod.SYSMON_STATS = tmp_path / "stats.json"
    monkeypatch.setattr(mod, "_obs_is_open", lambda: False)  # whatever this Mac runs
    yield mod
    mod._stop.set()


def test_state_file_is_outside_watched_tree(mis):
    assert SRC.parent not in mis.STATE_FILE.parents


def test_default_state_file_not_under_talon_dir(monkeypatch, load):
    monkeypatch.delenv("TALON_MODE_INDICATOR_STATE", raising=False)
    mod = load("trillium.plugin.mode_indicator.mode_indicator_state")
    assert Path.home() / ".talon" not in mod.STATE_FILE.parents
    assert (
        Path.home() / ".cache" / "talon" / "mode_indicator_state.json" == mod.STATE_FILE
    )


def test_update_notifies_listener_and_writes_file(mis):
    seen = []
    mis.add_listener(seen.append)
    mis.update(mode="command")
    assert seen[-1]["mode"] == "command"
    assert json.loads(mis.STATE_FILE.read_text())["mode"] == "command"
    n = len(seen)
    mis.update(mode="command")  # unchanged: no flush, no notify
    assert len(seen) == n


def test_flush_preserves_external_keys(mis):
    mis.STATE_FILE.parent.mkdir(parents=True)
    mis.STATE_FILE.write_text(json.dumps({"static_percent": "42%"}))
    mis.update(mode="dictation")
    assert json.loads(mis.STATE_FILE.read_text())["static_percent"] == "42%"


def test_external_keys_reach_listeners(mis):
    seen = []
    mis.add_listener(seen.append)
    mis.STATE_FILE.parent.mkdir(parents=True)
    mis.STATE_FILE.write_text(json.dumps({"static_percent": "7%", "mode": "bogus"}))
    ext = mis._fetch_external()
    assert ext == {"static_percent": "7%"}  # own keys never taken from disk
    mis._apply_external(ext)
    assert seen[-1]["static_percent"] == "7%"
    assert mis._fetch_external() is None  # unchanged mtime


def test_obs_python_uses_setting(mis, monkeypatch):
    monkeypatch.setattr(mis, "_obs_is_open", lambda: True)
    talon.settings._values["user.mode_indicator_obs_python"] = "/opt/py"
    try:
        assert mis._obs_python() == "/opt/py"
    finally:
        talon.settings._values.pop("user.mode_indicator_obs_python", None)


def test_obs_python_needs_no_pyenv(mis, tmp_path, monkeypatch):
    monkeypatch.setattr(mis, "_obs_is_open", lambda: True)
    python = tmp_path / "bin" / "python3"
    python.parent.mkdir()
    python.write_text("#!/bin/sh\nexit 0\n")  # every import succeeds
    python.chmod(0o755)
    monkeypatch.setenv("PATH", str(python.parent))
    assert mis._obs_python() == str(python)


def test_fetch_obs_runs_given_python_and_parses(mis, monkeypatch):
    calls = []

    class R:
        returncode = 0
        stdout = json.dumps({"streaming": True, "recording": False, "scene": "Main"})

    monkeypatch.setattr(
        mis.subprocess, "run", lambda cmd, **kw: calls.append(cmd) or R()
    )
    out = mis._fetch_obs_status("/x/python")
    assert calls[0][0] == "/x/python"
    assert out == {"obs_streaming": True, "obs_recording": False, "obs_scene": "Main"}


def test_fetch_obs_failure_reports_off(mis, monkeypatch):
    def boom(*a, **k):
        raise OSError("no python")

    monkeypatch.setattr(mis.subprocess, "run", boom)
    assert mis._fetch_obs_status("/nope") == {
        "obs_streaming": False,
        "obs_recording": False,
        "obs_scene": "",
    }


def test_fetch_sysmon(mis):
    mis.SYSMON_STATS.write_text(
        json.dumps(
            {"cpu": {"per_core": [1, 2]}, "memory": {"percent": 50, "pressure": 1}}
        )
    )
    assert mis._fetch_sysmon() == {
        "cpu_per_core": [1, 2],
        "mem_percent": 50,
        "mem_pressure": 1,
    }
    mis.SYSMON_STATS.unlink()
    assert mis._fetch_sysmon() == {}


def test_worker_blocking_work_stays_off_calling_thread(mis, monkeypatch):
    main = threading.get_ident()
    fetch_threads = []
    posted = []
    done = threading.Event()

    def slow_obs(python):
        fetch_threads.append(threading.get_ident())
        return {"obs_scene": "S"}

    monkeypatch.setattr(mis, "_fetch_obs_status", slow_obs)
    monkeypatch.setattr(mis, "_obs_python", lambda: "py")

    def post(fn):
        posted.append(fn)
        done.set()
        mis._stop.set()

    t = threading.Thread(target=mis._worker_loop, args=(post,), daemon=True)
    t.start()
    assert done.wait(5)
    t.join(5)
    assert fetch_threads and fetch_threads[0] != main
    # nothing applied until the posted callback runs on the "main" thread
    assert mis._state["obs_scene"] == ""
    posted[0]()
    assert mis._state["obs_scene"] == "S"


def test_start_worker_is_idempotent_daemon(mis):
    mis.start_worker()
    first = mis._worker
    mis.start_worker()
    assert mis._worker is first and first.daemon
    mis._stop.set()
    first.join(5)


def test_on_ready_registers_no_slow_cron_pollers(mis, monkeypatch):
    jobs = []
    monkeypatch.setattr(mis.cron, "interval", lambda p, cb: jobs.append(cb))
    monkeypatch.setattr(mis, "start_worker", lambda: None)
    talon.settings._values.update(
        {"user.week_reset_day": 3, "user.week_reset_hour": 12}
    )
    mis.on_ready()
    names = {getattr(cb, "__name__", "") for cb in jobs}
    assert "_poll_obs_status" not in names and "_poll_sysmon" not in names
