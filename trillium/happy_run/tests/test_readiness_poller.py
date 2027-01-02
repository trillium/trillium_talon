"""When happy_run decides a terminal is ready, and where it records window titles.

Source: happy_run types into a new window only once its title settles or shows the marker,
and a privacy fix keeps the titles it records out of this public repository.
"""

import json
import subprocess

import talon

# Talon imports this file too, and only the test stubs have test_mode.
if hasattr(talon, "test_mode"):
    import pytest
    from talon import ui

    from trillium.happy_run import readiness_poller
    from trillium.happy_run.readiness_poller import (
        poll_for_marker,
        poll_for_stability,
        record_titles,
    )

    SHELL = "trilliumsmith — -zsh"
    HAPPY = "tdd_guard — ✳ Build Request — bun"
    WINDOW_ID = 26254

    class Terminal:
        """Terminal with one window, which shows `titles` in turn, one per check.

        The window closes after the last title. Each check gets a new window object, so a
        poll that reads the one it was started with never sees a title change.
        """

        def __init__(self, titles):
            self.titles = list(titles)
            self.checks = 0

        def windows(self):
            shown = self.titles[self.checks : self.checks + 1]
            self.checks += 1
            return [ui.Window(title=title, app=self, id=WINDOW_ID) for title in shown]

    @pytest.fixture
    def run(monkeypatch):
        """Call it with a poll and the titles to show; it returns the terminal once the poll ends."""
        waiting = []
        monkeypatch.setattr(
            readiness_poller.cron, "after", lambda delay, check: waiting.append(check)
        )

        def run(poll, titles):
            terminal = Terminal(titles)
            poll(terminal, ui.Window(title="", app=terminal, id=WINDOW_ID))
            while waiting:
                waiting.pop()()
            return terminal

        return run

    @pytest.fixture
    def ready():
        """The (app, window id, title) of each time a poll said the terminal is ready."""
        return []

    @pytest.fixture
    def stability(run, ready):
        def callback(app, window):
            ready.append((app, window.id, window.title))

        return lambda titles: run(
            lambda app, window: poll_for_stability(app, window, callback), titles
        )

    @pytest.fixture
    def marker(run, ready):
        def callback(app, window):
            ready.append((app, window.id, window.title))

        return lambda titles: run(
            lambda app, window: poll_for_marker(app, window, "✳", callback), titles
        )

    class TestStability:
        def test_title_stable_fires_after_threshold(self, stability, ready):
            terminal = stability([SHELL] * 10)
            # The first check has nothing to compare with; three more see the same title.
            assert terminal.checks == 4
            assert ready == [(terminal, WINDOW_ID, SHELL)]

        def test_title_not_stable_yet(self, stability, ready):
            stability([SHELL] * 3)
            assert ready == []

        def test_title_change_resets_count(self, stability, ready):
            terminal = stability(["loading..."] * 3 + [SHELL] * 10)
            assert terminal.checks == 7
            assert ready == [(terminal, WINDOW_ID, SHELL)]

        def test_title_churns_then_stabilizes(self, stability, ready):
            terminal = stability(
                ["trilliumsmith", "trilliumsmith — login"] + [SHELL] * 10
            )
            assert terminal.checks == 6
            assert ready == [(terminal, WINDOW_ID, SHELL)]

        def test_never_stabilizes(self, stability, ready):
            terminal = stability(["a", "b"] * 50)
            assert ready == []
            # 20 seconds, at two checks a second.
            assert terminal.checks == 40

    class TestMarker:
        def test_marker_found(self, marker, ready):
            terminal = marker([SHELL, SHELL, HAPPY, HAPPY])
            assert terminal.checks == 3
            assert ready == [(terminal, WINDOW_ID, HAPPY)]

        def test_marker_not_found(self, marker, ready):
            terminal = marker([SHELL] * 100)
            assert ready == []
            assert terminal.checks == 40

        def test_marker_empty_title(self, marker, ready):
            terminal = marker(["", HAPPY])
            assert terminal.checks == 2
            assert ready == [(terminal, WINDOW_ID, HAPPY)]

        def test_marker_at_start(self, marker, ready):
            terminal = marker(["✳ Ready"])
            assert ready == [(terminal, WINDOW_ID, "✳ Ready")]

    class TestWindowGone:
        @pytest.mark.parametrize("poll", ["stability", "marker"])
        def test_closing_the_window_ends_the_poll(self, poll, ready, request):
            terminal = request.getfixturevalue(poll)([SHELL, SHELL])
            assert terminal.checks == 3
            assert ready == []

    class TestRecording:
        def test_recorded_titles_stay_out_of_git(self, run, monkeypatch, tmp_path):
            copy = tmp_path / "recordings.json"
            copy.write_text("[]")
            opened = []

            def open_copy(path, mode="r"):
                opened.append(path)
                return copy.open(mode)

            # The real file can hold the titles of whoever runs the tests.
            monkeypatch.setattr(readiness_poller, "open", open_copy, raising=False)

            run(record_titles, [SHELL, SHELL, HAPPY])

            (recording,) = json.loads(copy.read_text())
            assert [entry["title"] for entry in recording["entries"]] == [SHELL, HAPPY]
            # Git calls no file it tracks ignored, so this also fails if it is committed again.
            ignored = subprocess.run(
                ["git", "check-ignore", "--", *opened],
                cwd=readiness_poller.RECORDING_DIR,
                capture_output=True,
                text=True,
            )
            assert ignored.stdout.splitlines() == opened
