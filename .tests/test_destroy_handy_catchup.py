"""destroy catches the Handy bridge up before reading phrase history.

Handy saves its row before pasting, but Talon only hears of it when fs.watch
fires. destroy inside that window used to delete the previous entry. Throwaway
sqlite files only; no real dictation data is read."""

import talon

if hasattr(talon, "test_mode"):
    import sqlite3
    import sys
    import types

    import pytest

    from trillium import clear_text_commands
    from trillium.plugin.whisper_last import handy_data, handy_undo

    @pytest.fixture
    def env(tmp_path, monkeypatch, talon_actions):
        db = tmp_path / "history.db"
        c = sqlite3.connect(db)
        c.execute(
            "CREATE TABLE transcription_history (timestamp INTEGER, "
            "transcription_text TEXT, post_processed_text TEXT)"
        )
        c.execute("INSERT INTO transcription_history VALUES (10, 'previous', NULL)")
        c.commit()
        settings = tmp_path / "settings_store.json"
        settings.write_text('{"settings": {"append_trailing_space": false}}')

        monkeypatch.setattr(handy_data, "DB_PATH", db)
        monkeypatch.setattr(handy_data, "SETTINGS_PATH", settings)
        monkeypatch.setattr(
            handy_data,
            "get_since",
            lambda cursor, p=None, _f=handy_data.get_since: _f(cursor, db),
        )
        monkeypatch.setattr(handy_undo, "_last_consumed_ts", 10.0)
        monkeypatch.setattr(
            clear_text_commands, "_catch_up_paste_bridges", _handy_only
        )

        # `..core.text` is relative to the Talon user package; fake one here.
        history = ["previous"]
        ph = types.ModuleType("fakepkg.core.text.phrase_history")
        ph.phrase_history = history
        for name, mod in {
            "fakepkg": types.ModuleType("fakepkg"),
            "fakepkg.core": types.ModuleType("fakepkg.core"),
            "fakepkg.core.text": types.ModuleType("fakepkg.core.text"),
            "fakepkg.core.text.phrase_history": ph,
        }.items():
            monkeypatch.setitem(sys.modules, name, mod)
        sys.modules["fakepkg.core.text"].phrase_history = ph
        monkeypatch.setattr(clear_text_commands, "__package__", "fakepkg.sub")
        talon_actions.register_test_action(
            "user", "add_phrase_to_history", lambda t: history.insert(0, t)
        )
        talon_actions.register_test_action("user", "clear_last_phrase", lambda: None)
        talon_actions.register_test_action(
            "user", "show_follow_on_hints", lambda *a: None
        )
        monkeypatch.setattr(clear_text_commands, "_destroy_stack", [])
        return c, settings, history

    def _handy_only():
        handy_undo._consume_new_recordings()

    def _add(c, ts, text, post=None):
        c.execute(
            "INSERT INTO transcription_history VALUES (?, ?, ?)", (ts, text, post)
        )
        c.commit()

    def test_destroy_takes_row_newer_than_cursor(env, talon_actions):
        c, _, _ = env
        _add(c, 20, "just pasted")
        talon_actions.user.clear_last_dictation()
        assert clear_text_commands._destroy_stack == ["just pasted"]

    def test_destroy_uses_post_processed_text(env, talon_actions):
        c, _, _ = env
        _add(c, 20, "raw words", "Clean words.")
        talon_actions.user.clear_last_dictation()
        assert clear_text_commands._destroy_stack == ["Clean words."]

    def test_destroy_adds_trailing_space_from_setting(env, talon_actions):
        c, settings, _ = env
        settings.write_text('{"settings": {"append_trailing_space": true}}')
        _add(c, 20, "spaced")
        talon_actions.user.clear_last_dictation()
        assert clear_text_commands._destroy_stack == ["spaced "]

    def test_catch_up_is_idempotent(env):
        c, _, history = env
        _add(c, 20, "once")
        handy_undo._consume_new_recordings()
        handy_undo._consume_new_recordings()
        assert history == ["once", "previous"]

    def test_catch_up_helper_survives_unimportable_bridges(monkeypatch):
        # Relative imports cannot resolve under the test package, so every
        # bridge import fails; the helper must swallow that, not raise.
        monkeypatch.setattr(clear_text_commands, "__package__", "no.such.pkg")
        clear_text_commands._catch_up_paste_bridges()
