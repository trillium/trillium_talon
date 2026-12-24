"""The Handy and OpenSuperWhisper undo bridges watch only their database file.

Talon's fs.watch is recursive, so watching each app's folder made Talon re-stat
every recording kept beside the database (4,222 files on one Mac) on each
rescan. Watching the database file alone must still deliver each new dictation
to phrase history. Throwaway sqlite files laid out like each app's folder; no
real dictation data is read."""

import talon

if hasattr(talon, "test_mode"):
    import sqlite3

    import pytest

    from trillium.plugin.whisper_last import (
        handy_data,
        handy_undo,
        whisper_data,
        whisper_undo,
    )

    @pytest.fixture
    def watches(monkeypatch):
        registered = {}
        monkeypatch.setattr(talon.fs, "_callbacks", registered)
        return registered

    @pytest.fixture
    def history(talon_actions):
        pushed = []
        talon_actions.register_test_action(
            "user", "add_phrase_to_history", pushed.append
        )
        return pushed

    def _app_folder(tmp_path, name, recording):
        folder = tmp_path / name
        (folder / "recordings").mkdir(parents=True)
        (folder / "recordings" / recording).write_bytes(b"RIFF")
        return folder

    def test_handy_watches_history_db_and_records_new_dictation(
        tmp_path, monkeypatch, watches, history
    ):
        folder = _app_folder(tmp_path, "com.pais.handy", "handy-1798068619.wav")
        db = folder / "history.db"
        c = sqlite3.connect(db)
        c.execute(
            "CREATE TABLE transcription_history (timestamp INTEGER, "
            + "transcription_text TEXT, post_processed_text TEXT)"
        )
        c.execute(
            "INSERT INTO transcription_history VALUES (1798068478, 'earlier', NULL)"
        )
        c.commit()
        settings = folder / "settings_store.json"
        settings.write_text('{"settings": {"append_trailing_space": true}}')
        monkeypatch.setattr(handy_data, "DB_PATH", db)
        monkeypatch.setattr(handy_data, "SETTINGS_PATH", settings)

        handy_undo.on_ready()
        assert list(watches) == [str(db)]

        c.execute(
            "INSERT INTO transcription_history VALUES "
            + "(1798068619, 'push the branch', NULL)"
        )
        c.commit()
        talon.fs.simulate_change(str(db))
        assert history == ["push the branch "]

    def test_whisper_watches_recordings_sqlite_and_records_new_dictation(
        tmp_path, monkeypatch, watches, history, talon_actions
    ):
        old_id = "0B9A7E31-64C2-4F0D-9E58-7C1D2A3B4E5F"
        new_id = "5E1F0C2A-9B7D-4C1E-8A3F-2D6B9E0F1A47"
        folder = _app_folder(tmp_path, "ru.starmel.OpenSuperWhisper", f"{new_id}.wav")
        db = folder / "recordings.sqlite"
        c = sqlite3.connect(db)
        c.execute(
            "CREATE TABLE recordings (id TEXT PRIMARY KEY, timestamp DATETIME, "
            + "fileName TEXT, transcription TEXT, duration DOUBLE)"
        )
        c.execute(
            "INSERT INTO recordings VALUES (?, '2026-10-11 18:50:02.114', ?, "
            + "'earlier', 1.2)",
            (old_id, f"{old_id}.wav"),
        )
        c.commit()
        monkeypatch.setattr(whisper_data, "DB_PATH", db)
        talon_actions.register_test_action("clip", "text", lambda: "open the log")

        whisper_undo.on_ready()
        assert list(watches) == [str(db)]

        c.execute(
            "INSERT INTO recordings VALUES (?, '2026-10-11 18:52:49.487', ?, "
            + "'open the log', 0.9)",
            (new_id, f"{new_id}.wav"),
        )
        c.commit()
        talon.fs.simulate_change(str(db))
        assert history == ["open the log"]
