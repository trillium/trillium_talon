"""plugin/recall: which herdr command recall runs, and where it raises a window.

Intent: recall reaches herdr on a computer whose herdr is not on Talon's PATH, and on
Linux, which has no `open -a`, it focuses a tab without a failed launch in the log.
talon_recall copies these files, and its own tests expect the same of the copies.
"""

import subprocess

import pytest


@pytest.fixture
def ran(monkeypatch):
    """Every command line the test started, none of which really runs."""
    ran = []

    def run(command, **_options):
        ran.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="{}")

    monkeypatch.setattr(subprocess, "run", run)
    return ran


@pytest.fixture
def herdr_off_the_path(tmp_path, monkeypatch, python_tool):
    """A herdr in ~/.local/bin only, on a computer without a Homebrew one."""
    (tmp_path / "empty").mkdir()
    (tmp_path / ".local" / "bin").mkdir(parents=True)
    monkeypatch.delenv("HERDR_BIN", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setenv("HOME", str(tmp_path))
    return python_tool(tmp_path / ".local" / "bin" / "herdr", "")


def test_a_herdr_off_talons_path_is_found(load_plugin, herdr_off_the_path, monkeypatch):
    agents = load_plugin("plugin.recall.recall_herdr_agents")
    # The computer running the tests may have a Homebrew herdr of its own.
    user_folders = [f for f in agents._HERDR_FALLBACKS if f.startswith("~")]
    monkeypatch.setattr(agents, "_HERDR_FALLBACKS", user_folders)

    assert agents.resolve_herdr() == herdr_off_the_path

    monkeypatch.setenv("HERDR_BIN", "/opt/other/herdr")
    assert agents.resolve_herdr() == "/opt/other/herdr"


@pytest.mark.parametrize(
    ("platform", "raised"),
    [("darwin", [["open", "-a", "WezTerm"]]), ("linux", [])],
)
def test_focusing_a_tab_raises_its_terminal_on_a_mac_only(
    load_plugin, monkeypatch, ran, platform, raised
):
    monkeypatch.setenv("HERDR_BIN", "/opt/other/herdr")
    focus = load_plugin("plugin.recall.herdr_focus")
    monkeypatch.setattr(focus.reentry_card, "on_switch", lambda _target: None)
    monkeypatch.setattr(focus, "arm_click_dictation", lambda: None)
    monkeypatch.setattr("sys.platform", platform)

    focus.Actions.herdr_focus_tab("mayor")

    assert ran == [["/opt/other/herdr", "agent", "focus", "mayor"], *raised]


def test_another_computers_pane_is_focused_with_that_computers_herdr(
    load_plugin, monkeypatch, ran
):
    monkeypatch.setenv("HERDR_BIN", "/opt/other/herdr")
    monkeypatch.setattr("sys.platform", "linux")
    panels = load_plugin("plugin.recall.recall_herdr_panels")

    panels._focus_live_pane(
        {"host": "mini1", "panes": [{"pane_id": "w2:p2", "focused": True}]}
    )

    assert ran == [["ssh", "mini1", "herdr", "agent", "focus", "w2:p2"]]
