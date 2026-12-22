"""Handy data access — read-only queries against Handy's history SQLite DB.

Pure data layer with no Talon imports. Handy stores `timestamp` as unix
seconds (UTC) in `transcription_history`.
"""

import json
import sqlite3
from pathlib import Path

DB_PATH = (
    Path.home() / "Library" / "Application Support" / "com.pais.handy" / "history.db"
)
SETTINGS_PATH = DB_PATH.parent / "settings_store.json"

# The text Handy actually pastes: post-processed when present, else the raw
# transcription (same rule as Handy's own tray). Older schemas without the
# post_processed_text column fall back to the raw column.
_PASTED = "COALESCE(NULLIF(post_processed_text, ''), transcription_text)"
_RAW = "transcription_text"


def _query(conn, sql_tmpl: str, params=()):
    try:
        return conn.execute(sql_tmpl.format(col=_PASTED), params).fetchall()
    except sqlite3.OperationalError:
        return conn.execute(sql_tmpl.format(col=_RAW), params).fetchall()


def append_trailing_space(settings_path: Path | None = None) -> bool:
    """Whether Handy appends a space after each paste (its append_trailing_space).

    Missing or unreadable settings mean False. Handy restores the clipboard after
    pasting, so the setting is the reliable source, not the clipboard.
    """
    path = settings_path or SETTINGS_PATH
    try:
        data = json.loads(path.read_text())
        return data["settings"]["append_trailing_space"] is True
    except (OSError, ValueError, KeyError, TypeError):
        return False


def get_latest(db_path: Path | None = None) -> tuple[float, str] | None:
    """Return (unix_seconds, text) of Handy's newest non-empty dictation, or None.

    Opens the DB with mode=ro; a missing file, locked DB or schema surprise
    yields None so the caller falls back to Whisper.
    """
    path = db_path or DB_PATH
    if not path.exists():
        return None
    conn = None
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        rows = _query(
            conn,
            "SELECT timestamp, {col} FROM transcription_history "
            + "WHERE transcription_text IS NOT NULL AND transcription_text != '' "
            + "ORDER BY timestamp DESC LIMIT 1",
        )
        row = rows[0] if rows else None
    except sqlite3.Error:
        return None
    finally:
        if conn is not None:
            conn.close()
    if not row:
        return None
    return float(row[0]), row[1]


def get_since(cursor: float, db_path: Path | None = None) -> list[tuple[float, str]]:
    """Return [(unix_seconds, text)] of non-empty rows strictly newer than cursor, oldest first."""
    path = db_path or DB_PATH
    if not path.exists():
        return []
    conn = None
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        rows = _query(
            conn,
            "SELECT timestamp, {col} FROM transcription_history "
            + "WHERE transcription_text IS NOT NULL AND transcription_text != '' "
            + "AND timestamp > ? ORDER BY timestamp ASC",
            (cursor,),
        )
    except sqlite3.Error:
        return []
    finally:
        if conn is not None:
            conn.close()
    return [(float(ts), text) for ts, text in rows]
