"""The herder's agent-list refresh closes the pipe it reads.

Talon logged an unclosed-file ResourceWarning about once a minute on two Macs,
from the 60-second refresh that read `herdr agent list` through a pipe and
never closed it. A stand-in herdr prints a fixed agent list; the sayable list
file goes to tmp_path.
"""

import gc
import importlib.util
import time
import warnings
from pathlib import Path

import pytest

_PATH = (
    Path(__file__).resolve().parent.parent
    / "trillium"
    / "plugin"
    / "herder"
    / "herder.py"
)
AGENTS = (
    '{"result": {"agents": [{"name": "muse"}, {"name": "scout"}, {"name": "muse"}]}}'
)


@pytest.fixture
def herder(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("herder_under_test", _PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    stand_in = tmp_path / "herdr"
    stand_in.write_text(f"#!/bin/sh\nprintf '%s' '{AGENTS}'\n")
    stand_in.chmod(0o755)
    monkeypatch.setattr(module, "_HERDR", str(stand_in))
    monkeypatch.setattr(module, "_LIST_FILE", tmp_path / "herder_targets.talon-list")
    return module


def _refresh_to_end(herder):
    herder._refresh()
    deadline = time.monotonic() + 10
    while herder._pending_proc is not None and time.monotonic() < deadline:
        time.sleep(0.02)
        herder._poll_refresh()
    assert herder._pending_proc is None, "refresh never finished"


def test_refresh_reads_the_agent_list_and_leaves_no_open_pipe(herder):
    # Earlier tests' garbage would otherwise be collected, and warn, in here.
    gc.collect()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        _refresh_to_end(herder)
        gc.collect()

    assert herder.ctx.lists["user.herder_targets"] == {"muse": "muse", "scout": "scout"}
    assert [w for w in caught if issubclass(w.category, ResourceWarning)] == []
