"""The links overlay's scans start on a computer where nobody installed herdr-links.

Source: a bug fix. Talon ran `herdr-links` from ~/.local/bin. On one computer that was
a link to a file in another computer's home folder, so no scan ever started there, and
talon.log got a line for every named tab every minute.
"""

import time
from types import SimpleNamespace

import pytest

# Answers in the shape herdr 0.9.5 prints, for this computer and one saved machine.
HERDR = """
import json, sys
args = sys.argv[1:]
machine = ""
if args[0] == "--machine":
    machine, args = args[1], args[2:]
tab_id, label, url = {
    "": ("w4:t8", "Fixer", "https://github.com/example/app/pull/12"),
    "studio": ("w1:t2", "Zephyr", "https://docs.example.org/guide"),
}[machine]
pane = {"pane_id": tab_id.replace("t", "p"), "tab_id": tab_id,
        "workspace_id": tab_id.split(":")[0], "focused": True,
        "agent_status": "unknown", "cwd": "/"}
if args == ["machine", "list"]:
    print("m1", "studio", "me@studio", "default", "enabled", sep="\\t")
elif args == ["tab", "list"]:
    print(json.dumps({"id": "1", "result": {"type": "tab_list", "tabs": [
        {"tab_id": tab_id, "workspace_id": pane["workspace_id"], "label": label}]}}))
elif args == ["pane", "current"]:
    print(json.dumps({"id": "1", "result": {"type": "pane", "pane": pane}}))
elif args == ["pane", "list"]:
    print(json.dumps({"id": "1", "result": {"type": "pane_list", "panes": [pane]}}))
elif args[:3] == ["pane", "read", pane["pane_id"]]:
    print(f"$ gh pr create\\n{url}.\\n$ ")
else:
    sys.exit(f"unexpected: {args}")
"""


@pytest.fixture
def minute(load_plugin, monkeypatch, tmp_path, python_tool):
    """Call it for one minute of Talon's background scans; it returns the links module."""
    from talon import settings

    home = tmp_path / "home"
    installed = home / ".local" / "bin" / "herdr-links"
    installed.parent.mkdir(parents=True)
    installed.symlink_to(tmp_path / "another-computer" / "herdr-links")
    tools = tmp_path / "tools"
    tools.mkdir()
    python_tool(tools / "herdr", HERDR)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("TALON_POLL_DIR", str(tmp_path / "no-feed"))
    monkeypatch.setenv("PATH", str(tools), prepend=":")
    monkeypatch.setitem(settings._values, "user.links_capture_interval", 60)

    load_plugin("plugin.recall.herdr_tabs").refresh_all()
    links = load_plugin("trillium.herdr_links.links")
    clock = SimpleNamespace(now=time.time())
    monkeypatch.setattr(links, "time", SimpleNamespace(time=lambda: clock.now))

    def run():
        clock.now += 60
        links._tick()
        deadline = time.monotonic() + 20
        while links._runner.busy or links._runner.queue:
            assert time.monotonic() < deadline, "the scans did not finish"
            time.sleep(0.02)
            links._tick()
        return links

    return run


def start_failures(capfd):
    return capfd.readouterr().out.count("could not start herdr-links")


def test_scans_run_where_herdr_links_is_not_installed(minute, capfd):
    links = minute()

    assert links._live == {
        ("", "w4:t8"): {"https://github.com/example/app/pull/12"},
        ("studio", "w1:t2"): {"https://docs.example.org/guide"},
    }
    assert start_failures(capfd) == 0


def test_a_program_that_cannot_start_is_logged_once(minute, capfd, tmp_path):
    runner = minute()._runner
    works = runner.tool

    runner.tool = str(tmp_path / "gone")
    for _ in range(3):
        minute()
    assert start_failures(capfd) == 1

    runner.tool = works
    minute()
    runner.tool = str(tmp_path / "gone")
    minute()
    assert start_failures(capfd) == 1
