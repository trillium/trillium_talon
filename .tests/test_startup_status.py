"""The startup status file counts each boot's errors and warnings as Talon's own end-of-startup summary does.

Intent (a bug fix): ~/.talon/startup_status.json said 0 errors and success true on every Mac although each boot
logged failed imports, because it was written from the "ready" event, before Talon prints its summary. A boot with
errors must read success false and raise a notification. The logs are trimmed real talon.log boots: the beta on the
MacBook (Dec 22, 2026, 8:23 PM, whose file said 0 errors), and the public release (0.4.0) on mini0.
"""

import importlib
import json
from pathlib import Path

import pytest
import talon

FIXTURES = Path(__file__).parent / "fixtures" / "talon_live_sync"
BETA_BOOT = FIXTURES / "talon_2026-12-22_boot_end_of_startup.log"
PUBLIC_BOOTS = FIXTURES / "talon_2026-12-22_public_boots.log"
STALLED_BOOT = FIXTURES / "talon_2026-12-13_public_boot_stalled.log"


@pytest.fixture
def notified():
    return []


@pytest.fixture
def status(tmp_path, monkeypatch, notified):
    """The module with its log, status file and history in tmp_path, its notifications recorded, and no cron job.

    It is imported here, not at the top: loading it starts its poll, which reads ~/.talon/talon.log if another test
    fires every cron job.
    """
    ss = importlib.import_module("trillium.core.startup_status")
    talon.Cron.reset()
    monkeypatch.setattr(ss, "TALON_LOG", tmp_path / "talon.log")
    monkeypatch.setattr(ss, "STATUS_FILE", tmp_path / "startup_status.json")
    monkeypatch.setattr(ss, "STATUS_HISTORY_DIR", tmp_path / "startup_history")
    monkeypatch.setattr(
        ss.app, "notify", lambda title="", body="", sound=False: notified.append(title)
    )
    yield ss
    ss.watch.stop()
    talon.Cron.reset()


def poll(ss, times=1):
    for _ in range(times):
        if ss.watch.job is None:
            return
        talon.cron.trigger(ss.watch.job)


def written(ss):
    return json.loads(ss.STATUS_FILE.read_text()) if ss.STATUS_FILE.exists() else None


def test_beta_boot_is_recorded_from_talons_summary_not_before_it(status, notified):
    text = BETA_BOOT.read_text()
    launch = text.index("2026-12-22 20:23:45.668 DEBUG init: Dispatched launch events")
    # Talon runs the ready callbacks before it logs the launch line, so this is the log the old file was written from.
    status.TALON_LOG.write_text(text[:launch])
    status.watch.start()
    poll(status, 5)
    assert written(status) is None

    status.TALON_LOG.write_text(text)
    poll(status)
    result = written(status)
    assert (result["error_count"], result["warning_count"]) == (6, 75)
    assert (result["success"], result["finished"]) == (False, True)
    assert result["boot_started"] == "2026-12-22 20:23:30.977"
    assert [e["module"] for e in result["errors"]] == [
        "user.most_recent_command_playback.play_recent_flacs",
        "user.trillium_talon.test.test_mode_indicator_state",
        "user.trillium_talon.trillium.plugin.prose_overlay.tests.cursorless-upstream.data.playground.python.maps_and_lists",
        "user.trillium_talon.trillium.plugin.prose_overlay.tests.cursorless-upstream.data.playground.python.statements",
        "user.trillium_talon.trillium.plugin.prose_overlay.tests.cursorless-upstream.data.playground.python.strings",
        "user.trillium_talon.trillium.plugin.prose_overlay.tests.cursorless-upstream.data.playground.python.values",
    ]
    assert (
        result["errors"][0]["message"] == "ModuleNotFoundError: No module named 'utils'"
    )
    # The boot logged 79 warnings before its launch line; Talon counted the 75 it lists again after its summary.
    assert len(result["warnings"]) == 75
    assert notified == ["Startup: 6 error(s), 75 warning(s)"]


def test_public_release_boot_is_recorded_from_talons_summary(status, notified):
    status.TALON_LOG.write_text(PUBLIC_BOOTS.read_text())
    status.watch.start()
    poll(status, status.SETTLE_POLLS)
    result = written(status)
    assert result["boot_started"] == "2026-12-22 18:14:00.527"
    assert (result["error_count"], result["warning_count"], result["success"]) == (
        22,
        189,
        False,
    )
    assert sum(e["type"] == "import" for e in result["errors"]) == 20
    assert notified == ["Startup: 22 error(s), 189 warning(s)"]


def test_boot_that_never_logs_its_launch_line_is_recorded_unfinished(status, notified):
    status.TALON_LOG.write_text(STALLED_BOOT.read_text())
    status.watch.start()
    poll(status, status.GIVE_UP_POLLS - 1)
    assert written(status) is None

    poll(status)
    result = written(status)
    assert (result["finished"], result["success"]) == (False, False)
    assert (result["error_count"], result["warning_count"]) == (9, None)
    assert notified == ["Startup did not finish: 9 error(s) so far"]
