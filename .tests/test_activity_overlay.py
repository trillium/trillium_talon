"""The activity overlay lists processes in the sort mode it shows (talon-9lf).

The bug: the overlay called `_get_processes(sort_by=...)` while
activity_data's `_get_processes()` took no argument, so saying "activity"
raised TypeError and no panel appeared.

Fixtures are real readings from a Mac on 2026-12-13 (`ps -eo
pid,pcpu,rss,comm` and `lsof -iTCP -sTCP:LISTEN -nP -F pcn`), with the user
folder renamed. The expected orders below are worked out by hand from them.
"""

import importlib
import subprocess
import sys
import types
from pathlib import Path

import pytest
import talon

_ROOT = Path(__file__).resolve().parent.parent
_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "activity"
_PS = (_FIXTURES / "ps_pid_pcpu_rss_comm_2026-12-13.txt").read_text()
_LSOF = (_FIXTURES / "lsof_tcp_listen_2026-12-13.txt").read_text()

# activity_overlay imports `...trillium.utils`, so load the repo as a package.
_PKG = "activity_repo_under_test"
_pkg = types.ModuleType(_PKG)
_pkg.__path__ = [str(_ROOT)]
sys.modules[_PKG] = _pkg
overlay = importlib.import_module(f"{_PKG}.core.system.activity_overlay")
data = importlib.import_module(f"{_PKG}.core.system.activity_data")

# launchd is skipped (idle). next-server (port 3748) and dolt (port 3308)
# listen on dev ports, so the cpu sort puts them first.
EXPECTED_PIDS = {
    "cpu": [59369, 60740, 36735, 93485, 17412, 308, 67466, 162, 456, 131],
    "mem": [67466, 17412, 36735, 93485, 59369, 60740, 162, 308, 131, 456],
    "combined": [36735, 93485, 17412, 308, 67466, 59369, 162, 456, 131, 60740],
}


@pytest.fixture(autouse=True)
def readings(monkeypatch):
    def check_output(argv, **kw):
        if argv[0] == "ps":
            return _PS
        if argv[0] == "lsof":
            return _LSOF
        raise AssertionError(f"unexpected command {argv}")

    monkeypatch.setattr(data.subprocess, "check_output", check_output)
    monkeypatch.setattr(overlay._overlay, "freeze", lambda: None)
    talon.Storage.reset()
    yield
    talon.Storage.reset()


@pytest.mark.parametrize("mode", ["cpu", "mem", "combined"])
def test_sort_mode_orders_the_rows(mode):
    overlay.set_sort_mode(mode)
    assert [r.pid for r in overlay.get_rows()] == EXPECTED_PIDS[mode]


def test_sort_mode_is_remembered():
    overlay.set_sort_mode("mem")
    assert talon.storage.get("activity-sort-mode") == "mem"


def test_panel_draws_every_row(mock_canvas):
    overlay.set_sort_mode("cpu")
    overlay._on_draw(mock_canvas, overlay._overlay)
    drawn = " ".join(str(op[3]) for op in mock_canvas.drawings if op[0] == "text")
    for name in ("next-server (v16.5.1)", "dolt", "Infinitary", "tailscaled"):
        assert name in drawn
