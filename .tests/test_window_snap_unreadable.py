"""`snap <position>` ends cleanly when Talon cannot read the active window.

Bug from Talon's log on a Mac: just after focus moved to an app with no window
Talon could read (Talon reported it as window `id=-1` with an empty title),
saying `snap left` raised `talon.ui.UIErr: window not found` at
`_snap_window_helper`'s `window.screen.visible_rect` and logged a
TalonScriptError stack trace. There was no window to move.
"""

import talon

if hasattr(talon, "test_mode"):
    from talon import actions, ui

    from core.windows_and_tabs.window_snap import _snap_positions

    class UnreadableWindow(ui.Window):
        @property
        def screen(self):
            raise ui.UIErr("window not found")

    def test_snap_with_an_unreadable_active_window_moves_nothing(monkeypatch):
        window = UnreadableWindow(title="", app="Infinitary", id=-1)
        window.rect = ui.Rect(120, 80, 1280, 800)
        monkeypatch.setattr(ui, "active_window", lambda: window)

        actions.user.snap_window(_snap_positions["LEFT"])

        assert window.rect == ui.Rect(120, 80, 1280, 800)
