"""Handy undo bridge: the Handy analog of whisper_undo.py.

Handy pastes by clipboard, bypassing Talon's dictation pipeline, so `destroy`
had nothing to delete. This watches Handy's history database file and pushes
each new transcription into the same phrase-history buffer `destroy` consumes,
taking the trailing space from Handy's append_trailing_space setting (Handy
restores the clipboard after pasting, so a clipboard probe cannot see it). No new
commands or delete logic.
"""

import logging

from talon import actions, app, fs

from . import handy_data

# Newest Handy timestamp (unix seconds) already pushed; seeded at startup so a
# reload never replays old dictations.
_last_consumed_ts = 0.0


def _consume_new_recordings():
    global _last_consumed_ts
    """Push new Handy rows into phrase history. Idempotent via the cursor, so
    `destroy` can call it to catch up before the fs.watch event has fired."""
    for ts, text in handy_data.get_since(_last_consumed_ts):
        trailing = " " if handy_data.append_trailing_space() else ""
        actions.user.add_phrase_to_history(text + trailing)
        _last_consumed_ts = ts
        logging.debug(
            "handy_undo: recorded %d chars at %s", len(text) + len(trailing), ts
        )


def _on_db_change(path: str, flags):
    _consume_new_recordings()


def on_ready():
    global _last_consumed_ts
    latest = handy_data.get_latest()
    _last_consumed_ts = latest[0] if latest else 0.0
    db = handy_data.DB_PATH
    # Watch the database file, not its folder: Talon's fs.watch is recursive and
    # re-stats every file under a folder on each rescan, and Handy keeps every
    # recording beside history.db, thousands of WAVs after months of use. Handy
    # opens and closes a connection for each write (its
    # src-tauri/src/managers/history.rs), so each saved dictation changes
    # history.db itself: directly in SQLite's default rollback-journal mode, and
    # through the closing checkpoint in WAL mode.
    if db.is_file():
        fs.watch(str(db), _on_db_change)
        print(f"[handy_undo] Ready - watching {db} (baseline {_last_consumed_ts})")
    else:
        print(f"[handy_undo] Handy db not found ({db}); Handy undo inactive")


app.register("ready", on_ready)
