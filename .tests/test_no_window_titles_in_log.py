"""Window titles stay out of talon.log.

Source: a privacy fix. Under Talon, print goes to talon.log, and so does the message of an
error an action raises. Switching, snapping and tracking windows wrote their titles there,
so a browser tab's or a message's title was kept in a plain text log.

Recall's own prints are in test_recall_no_titles_in_log.py.
"""

import talon

if hasattr(talon, "test_mode"):
    import itertools
    import sys
    from types import SimpleNamespace

    import pytest
    from talon import ui

    TITLE = "Statement for account 4417 - Example Bank"
    OTHER_TITLE = "Dana: see you at the clinic - Messages"
    TITLE_WORDS = ("statement", "4417", "example bank", "dana", "clinic")

    def _assert_no_titles(text):
        assert [word for word in TITLE_WORDS if word in text.lower()] == []

    class App:
        """A running app whose open windows a test changes as it goes."""

        bundle = "com.googlecode.iterm2"
        background = False

        def __init__(self, name, titles):
            self.name = name
            self.open = [
                ui.Window(title=title, app=self, id=window_id)
                for window_id, title in titles.items()
            ]

        def windows(self):
            return list(self.open)

        def focus(self):
            pass

    @pytest.fixture
    def run_app(monkeypatch):
        """Call it with an app to make it the only one running, and the one in front."""

        def run(app):
            monkeypatch.setattr(ui, "apps", lambda **query: [app], raising=False)
            monkeypatch.setattr(ui, "active_app", lambda: app, raising=False)
            monkeypatch.setattr(ui, "active_window", lambda: app.open[0])
            return app

        return run

    @pytest.fixture
    def next_check(talon_cron):
        """Call it to run the one check that is waiting; it says whether there was one."""

        def run():
            waiting = list(talon_cron._jobs)
            talon_cron._jobs.clear()
            for job in waiting:
                job["callback"]()
            return bool(waiting)

        return run

    # ── Switching and snapping ──

    @pytest.fixture
    def switcher(load_plugin, monkeypatch):
        # Its list of running apps needs egui, which only Talon ships.
        gui = SimpleNamespace(
            create_italic_text=str, open_gui=lambda: lambda draw: draw
        )
        monkeypatch.setitem(sys.modules, "repo_under_test.core.gui.gui", gui)
        return load_plugin("core.app_switcher.app_switcher")

    def test_switching_windows_with_the_debug_switcher(
        switcher, talon_actions, run_app, monkeypatch, log
    ):
        app = run_app(App("Example Browser", {7001: TITLE, 7002: OTHER_TITLE}))
        talon_actions.register_test_action("user", "get_running_app", lambda name: app)
        talon_actions.register_test_action("app", "window_next", app.open.reverse)
        monkeypatch.setattr(switcher.time, "sleep", lambda seconds: None)

        switcher.Actions.switcher_focus_print_backup("Example Browser")

        assert [window.id for window in app.open] == [7002, 7001]
        text = log()
        _assert_no_titles(text)
        assert "[next app guess] ->  7002" in text
        assert "[actual        ] ->  7002" in text

    def test_a_window_that_does_not_come_to_the_front(
        switcher, run_app, monkeypatch, log
    ):
        app = run_app(App("Example Browser", {7001: OTHER_TITLE, 7002: TITLE}))
        seconds = itertools.count()
        monkeypatch.setattr(switcher.time, "perf_counter", lambda: next(seconds))

        with pytest.raises(RuntimeError) as error:
            switcher.Actions.switcher_focus_window(app.open[1])

        _assert_no_titles(str(error.value))
        assert "7002" in str(error.value)
        _assert_no_titles(log())

    def test_laying_out_a_window_that_cannot_be_moved(load_plugin, talon_actions, log):
        plugin = load_plugin("core.windows_and_tabs.window_layout")
        stuck, movable = App("Example Browser", {7001: TITLE, 7002: OTHER_TITLE}).open

        def snap(position, window):
            if window is stuck:
                # Talon's own error for a window it can no longer read.
                raise ui.UIErr("window not found")

        talon_actions.register_test_action("user", "snap_window_to_position", snap)

        assert plugin.snap_next([stuck, movable], "LEFT") is movable

        text = log()
        _assert_no_titles(text)
        assert "failed to snap example browser's window 7001" in text
        assert "window not found" in text

    def test_noting_the_window_in_front(load_plugin, run_app, log):
        load_plugin("trillium._boolean_print.boolean_print")
        plugin = load_plugin("trillium.core.app_switcher.window_utils")
        app = run_app(App("Example Browser", {7001: TITLE}))

        plugin.Actions.update_recent_window_stack()

        assert [entry[0] for entry in plugin._recent_window_stack] == app.open
        text = log()
        _assert_no_titles(text)
        assert "[update_recent_window_stack] window 7001" in text

    # ── Workspaces ──

    @pytest.mark.parametrize(
        "recent, found",
        [
            (["/work/lamp", "/work/example-bank"], "/work/example-bank"),
            (["/work/lamp"], None),
        ],
        ids=["opened before", "never opened"],
    )
    def test_finding_the_workspace_in_front(
        load_plugin, run_app, monkeypatch, log, recent, found
    ):
        plugin = load_plugin("trillium.workspace.workspace")
        title = "4417.txt — Example Bank — Visual Studio Code"
        run_app(App("Code", {7001: title}))
        monkeypatch.setattr(plugin, "_get_recent_paths_from_vscode", lambda: recent)

        assert plugin._get_current_workspace_path() == found

        _assert_no_titles(log())

    # ── Happy run ──

    def test_running_a_command_in_a_new_happy_window(
        load_plugin, talon_actions, run_app, next_check, monkeypatch, log
    ):
        plugin = load_plugin("trillium.happy_run.happy_run")
        app = run_app(App("iTerm2", {7001: OTHER_TITLE}))
        new_window = ui.Window(title="Example Bank", app=app, id=7002)
        monkeypatch.setattr(
            plugin.subprocess, "run", lambda command: app.open.append(new_window)
        )
        typed = []
        monkeypatch.setattr(
            plugin.ctrl, "key_press", lambda key, app: typed.append(key), raising=False
        )

        plugin.Actions.happy_run("ls")
        new_window.title = TITLE
        while next_check():
            pass

        assert typed == [*"happy", "return", *"ls", "return"]
        assert new_window.focused
        text = log()
        _assert_no_titles(text)
        assert "found new window (id: 7002)" in text
        assert "restoring focus to new window (was: 7001)" in text
        assert "title changed" in text
        assert "title stable for 3 checks" in text

    def test_watching_terminal_titles(load_plugin, run_app, next_check, log):
        plugin = load_plugin("trillium.happy_run.happy_run")
        app = run_app(App("iTerm2", {7001: "Example Bank"}))

        plugin.Actions.happy_poll()
        app.open[0].title = TITLE
        while next_check():
            pass

        text = log()
        _assert_no_titles(text)
        assert "window 7001 found" in text
        assert "window 7001 title changed" in text
        assert "stopping poll" in text

    def test_running_a_prompt_in_a_new_happy_window(
        load_plugin, talon_actions, talon_clip, run_app, next_check, log
    ):
        plugin = load_plugin("trillium.happy_run.happy_run_action")
        app = run_app(App("Terminal", {7001: OTHER_TITLE}))
        new_window = ui.Window(title="Example Bank", app=app, id=7002)
        typed = []
        for action in ("switcher_focus_window", "save_window", "recall_window"):
            talon_actions.register_test_action("user", action, lambda target: None)
        talon_actions.register_test_action(
            "user", "terminal_new_window", lambda: app.open.append(new_window)
        )
        talon_actions.register_test_action("", "insert", typed.append)
        pasted = []
        talon_actions.register_test_action(
            "",
            "key",
            lambda key: pasted.append(talon_clip.text()) if key == "cmd-v" else None,
        )

        plugin.Actions.happy_run_full("/work", "sort the mail")
        while not typed and next_check():
            pass
        new_window.title = f"{plugin.HAPPY_MARKER} {TITLE}"
        while next_check():
            pass

        assert typed == ['cd "/work" && happy --yolo']
        assert pasted == ["sort the mail"]
        text = log()
        _assert_no_titles(text)
        assert "new window found (id: 7002)" in text
        assert "title stable" in text
        assert "found in title" in text
