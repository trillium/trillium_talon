"""Counts Handy's new dictation takes from its history database. No Talon imports.

The database is opened read-only. Text is counted in memory and never returned or stored.
"""

import contextlib
import json
import os
import sqlite3
import wave
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

HANDY_DIR = Path.home() / "Library" / "Application Support" / "com.pais.handy"
STATE_NAME = "handy.json"
# A failed take is saved with empty text and filled in when the person retries it.
MAX_EMPTY = 20

QUERY = """SELECT id, file_name, timestamp, transcription_text, post_processed_text
FROM transcription_history
WHERE source_name IS NULL AND (id > ? OR id IN (SELECT value FROM json_each(?)))
ORDER BY id"""


def _seconds_ms(path: Path) -> int:
    try:
        with wave.open(str(path), "rb") as audio:
            return round(audio.getnframes() * 1000 / audio.getframerate())
    except (OSError, EOFError, wave.Error, ZeroDivisionError):
        return 0


def _rows(database: Path, last_id: int, empty: list[int]):
    uri = f"file:{quote(str(database))}?mode=ro"
    with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=0.2)) as db:
        return db.execute(QUERY, (last_id, json.dumps(empty))).fetchall()


def _newest_id(database: Path) -> int:
    uri = f"file:{quote(str(database))}?mode=ro"
    with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=0.2)) as db:
        return (
            db.execute("SELECT max(id) FROM transcription_history").fetchone()[0] or 0
        )


def poll(state_dir, handy_dir=HANDY_DIR, write=None) -> None:
    """Call `write(when, words, ms)` once for each take not counted yet.

    The first run only notes the newest take, so old history is not counted as today's. The
    place reached is saved after each take, so a failed write is retried and not repeated.
    """
    database = Path(handy_dir) / "history.db"
    if not database.exists():
        return
    state_file = Path(state_dir) / STATE_NAME

    def save():
        state_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        partial = state_file.with_suffix(".tmp")
        partial.write_text(json.dumps(state))
        os.replace(partial, state_file)  # a torn state file would skip takes

    try:
        state = json.loads(state_file.read_text())
        last_id, empty = int(state["last_id"]), list(state["empty"])
    except (OSError, ValueError, KeyError, TypeError):
        state = {"last_id": _newest_id(database), "empty": []}
        save()
        return
    for row_id, file_name, stamp, text, processed in _rows(database, last_id, empty):
        words = len((processed or text or "").split())
        if words:
            ms = _seconds_ms(Path(handy_dir) / "recordings" / file_name)
            write(datetime.fromtimestamp(stamp).astimezone(), words, ms)
            empty = [i for i in empty if i != row_id]
        elif row_id not in empty:
            empty = [*empty, row_id][-MAX_EMPTY:]
        last_id = max(last_id, row_id)
        state = {"last_id": last_id, "empty": empty}
        save()
