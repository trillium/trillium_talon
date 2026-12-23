"""Saying "screen steps" has the MacBook's herdr agent start the guide.

Source: the task's goal (dotfiles docs/SCREEN-STEPS.md: the captain says "screen steps" to the
MacBook's agent). The herdr stand-in records its command line; the real herdr is never run."""

import json
import time

import pytest

from trillium import screen_steps


@pytest.fixture
def herdr(monkeypatch, tmp_path, python_tool, talon_cron, talon_settings):
    """A herdr that records its arguments and exits with the number in the `status` file."""
    log, status = tmp_path / "argv.json", tmp_path / "status"
    status.write_text("0")
    tool = python_tool(
        tmp_path / "herdr",
        "import json, sys\n"
        f"json.dump(sys.argv[1:], open({str(log)!r}, 'w'))\n"
        f"code = int(open({str(status)!r}).read())\n"
        "sys.stderr.write('no such agent' if code else '')\n"
        "sys.exit(code)\n",
    )
    talon_settings.set("user.screen_steps_agent", "macbook-agent")
    monkeypatch.setattr(screen_steps, "HERDR", tool)
    monkeypatch.setattr(screen_steps, "_pending", None)
    return log, status


def run_to_end(talon_cron):
    """Fire the module's poll timers until its herdr child has exited."""
    deadline = time.time() + 10
    while screen_steps._pending is not None and time.time() < deadline:
        talon_cron.trigger()
        time.sleep(0.05)
    assert screen_steps._pending is None


def test_command_prompts_the_named_agent_with_screen_steps(herdr, talon_cron):
    log, _ = herdr
    screen_steps.Actions.screen_steps_start()
    run_to_end(talon_cron)
    assert json.loads(log.read_text()) == ["agent", "prompt", "macbook-agent", "screen steps"]


def test_missing_agent_notifies_instead_of_failing_silently(herdr, talon_cron, monkeypatch):
    _, status = herdr
    status.write_text("1")
    shown = []
    monkeypatch.setattr(screen_steps.app, "notify", lambda *a, **k: shown.append(a))
    screen_steps.Actions.screen_steps_start()
    run_to_end(talon_cron)
    assert len(shown) == 1 and "macbook-agent" in shown[0][0]
