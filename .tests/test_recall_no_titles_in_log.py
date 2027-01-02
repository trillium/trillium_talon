"""Recall writes no window titles or app names into talon.log.

Under Talon, print goes to talon.log. Recall printed the app name and the start
of the window title at every focus change and every window save, so whatever a
browser tab or message window showed in its title ended up in the log.
"""

from types import SimpleNamespace

import pytest
import talon

if hasattr(talon, "test_mode"):
    from talon import ui

    from plugin.recall import (
        recall,
        recall_diag,
        recall_overlay_persistent,
        recall_save,
        recall_state,
    )

    TITLE = "Statement for account 4417 - Example Bank"
    APP = "Example Browser"

    def _window():
        return ui.Window(title=TITLE, app=SimpleNamespace(name=APP), id=4242)

    @pytest.fixture
    def quiet_save(monkeypatch):
        """save_window's disk writes and overlays become no-ops; the saved
        entry it adds is removed afterwards."""
        for name in ("save_to_disk", "update_window_list", "refresh_click_canvases"):
            monkeypatch.setattr(recall_save, name, lambda *a, **k: None)
        monkeypatch.setattr(
            recall_save.recall_overlay, "highlight_window", lambda *a, **k: None
        )
        monkeypatch.setattr(recall_state, "_persistent_highlight_enabled", False)
        window = _window()
        monkeypatch.setattr(ui, "active_window", lambda: window)
        yield
        recall_state.saved_windows.pop("demo", None)

    def test_focus_change_prints_no_title_or_app(capsys, monkeypatch):
        monkeypatch.setattr(recall_state, "_persistent_highlight_enabled", False)

        recall._on_focus_change(_window())

        out = capsys.readouterr().out
        assert TITLE[:20] not in out
        assert APP not in out

    def test_save_window_prints_no_title_or_app(capsys, quiet_save):
        recall_save.Actions.save_window("demo")

        out = capsys.readouterr().out
        assert recall_state.saved_windows["demo"]["title"] == TITLE
        assert TITLE[:20] not in out
        assert APP not in out

    def test_diagnostics_print_no_title_or_app(capsys, monkeypatch):
        window = _window()
        rect = ui.Rect(0, 0, 80, 20)
        for name, value in (
            ("_persistent_window", window),
            ("_pill_hit_rects", [("demo", rect)]),
            ("_click_canvases", [SimpleNamespace(blocks_mouse=True, rect=rect)]),
        ):
            monkeypatch.setattr(recall_overlay_persistent, name, value)
        monkeypatch.setitem(recall_state.saved_windows, "demo", {"id": window.id})
        window.app.windows = lambda: [window]
        monkeypatch.setattr(ui, "apps", lambda **query: [window.app], raising=False)

        recall_diag.Actions.recall_diag()

        out = capsys.readouterr().out
        assert "Active window: 4242" in out
        assert "[PASS] demo" in out
        assert "chain=OK -> window 4242" in out
        assert TITLE[:20] not in out
        assert APP not in out
