"""How happy_run finds the terminal window it just opened.

Source: happy_run types into the new window, so it must never pick one that was open before.
"""

import talon

# Talon imports this file too, and only the test stubs have test_mode.
if hasattr(talon, "test_mode"):
    import pytest
    from talon import ui

    from trillium.happy_run import window_tracker

    BUNDLE = "com.apple.Terminal"

    class Terminal:
        def __init__(self, ids):
            self.ids = ids

        def windows(self):
            return [ui.Window(title="-zsh", app=self, id=i) for i in self.ids]

    @pytest.fixture
    def launch(monkeypatch):
        """Call it with the window ids open before a launch and those each check finds.

        None means Terminal is not running; the last ids stay for every later check. It
        returns the ids of the windows handed on, and how many checks ran.
        """

        def run(before, *checks):
            waiting, found = [], []
            state = {"ids": before}

            def apps(bundle):
                assert bundle == BUNDLE
                return [] if state["ids"] is None else [Terminal(state["ids"])]

            monkeypatch.setattr(window_tracker.ui, "apps", apps, raising=False)
            monkeypatch.setattr(
                window_tracker.cron, "after", lambda delay, check: waiting.append(check)
            )
            windows_before = window_tracker.snapshot_windows(BUNDLE)
            waiting.append(
                lambda: window_tracker.poll_for_new_window(
                    BUNDLE, windows_before, lambda app, window: found.append(window.id)
                )
            )
            ran = 0
            while waiting:
                state["ids"] = checks[min(ran, len(checks) - 1)]
                waiting.pop()()
                ran += 1
            return found, ran

        return run

    class TestWindowDiff:
        def test_new_window_detected(self, launch):
            before = [101, 102, 103]
            assert launch(before, before, before, [*before, 104]) == ([104], 3)

        def test_no_new_window(self, launch):
            found, ran = launch([101, 102, 103], [101, 102, 103])
            assert found == []
            # Ten checks are 5 seconds; the eleventh only gives up.
            assert ran == 11

        def test_app_not_running_before(self, launch):
            assert launch(None, None, [], [104]) == ([104], 3)

        def test_multiple_new_windows(self, launch):
            found, ran = launch([101, 102], [101, 102, 103, 104])
            assert found in ([103], [104])
            assert ran == 1

        def test_window_closed_during_launch(self, launch):
            assert launch([101, 102, 103], [101, 103, 104]) == ([104], 1)
