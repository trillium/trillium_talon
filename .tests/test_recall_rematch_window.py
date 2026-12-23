"""rematch_window skips a window whose size Talon cannot read.

Bug from Talon's log: `AttributeError: Could not get window rect.` raised at
rematch_window's `window.rect.width` made the spoken recall command fail
instead of focusing the next matching window.
"""

from types import SimpleNamespace

import talon

if hasattr(talon, "test_mode"):
    from talon import ui

    from plugin.recall.recall_commands import rematch_window

    SAVED = {
        "id": 12345,
        "app": "Terminal",
        "title": "user@hostname: /Users/username/code/my-project",
        "path": "/Users/username/code/my-project",
    }

    class UnreadableWindow(ui.Window):
        @property
        def rect(self):
            raise AttributeError("Could not get window rect.")

        # ui.Window.__init__ assigns rect.
        @rect.setter
        def rect(self, _value):
            pass

    def _apps(monkeypatch, windows):
        terminal = SimpleNamespace(name="Terminal", windows=lambda: list(windows))
        monkeypatch.setattr(
            ui, "apps", lambda background=False: [terminal], raising=False
        )

    def test_unreadable_window_is_skipped_for_the_next_match(monkeypatch):
        closing = UnreadableWindow(title=SAVED["title"], id=200)
        live = ui.Window(title=SAVED["title"], id=201)
        _apps(monkeypatch, [closing, live])

        assert rematch_window(SAVED) is live

    def test_only_unreadable_windows_match_nothing(monkeypatch):
        _apps(monkeypatch, [UnreadableWindow(title=SAVED["title"], id=200)])

        assert rematch_window(SAVED) is None
