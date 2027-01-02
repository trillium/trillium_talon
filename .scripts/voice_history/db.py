"""The index: where it is, its schema, and how it and the sources are opened."""

import fcntl
import os
import shutil
import sqlite3
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

HOME = os.path.expanduser("~")
DEFAULT_DB = os.path.join(HOME, "data", "voice_history", "voice_history.db")

# Each belongs to another program, so the index never lands inside one.
PROTECTED = [
    os.path.join(HOME, ".talon"),
    os.path.join(HOME, "Library", "Application Support"),
    os.path.join(HOME, "Library", "Containers"),
    os.path.join(HOME, "code", "talon_recordings_db"),
]

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

-- incremental-read bookmark for the append-only jsonl
CREATE TABLE IF NOT EXISTS import_state (
  source TEXT PRIMARY KEY, byte_offset INTEGER NOT NULL, size INTEGER NOT NULL,
  head_hash TEXT NOT NULL, updated_at TEXT NOT NULL
);

-- one row per command_history.jsonl line. Key: (ts, source, seq).
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL,              -- local ISO time
  seq INTEGER NOT NULL,          -- index among rows sharing (ts, source); normally 0
  source TEXT NOT NULL,          -- voice | phone | mimic | repeat | reverse | parrot | sound_* | legacy (v1.x)
  day TEXT NOT NULL, hour INTEGER NOT NULL,
  schema_version TEXT,
  sound_name TEXT, sound_confidence REAL, sound_action TEXT,
  n_words INTEGER, n_commands INTEGER,
  app_name TEXT, app_bundle TEXT, window_id INTEGER,
  microphone TEXT, hostname TEXT,
  modes TEXT,                    -- JSON array
  n_tags INTEGER, success INTEGER,
  UNIQUE (ts, source, seq)
);
CREATE INDEX IF NOT EXISTS events_day ON events(day);
CREATE INDEX IF NOT EXISTS events_source ON events(source);

-- one row per matched command inside an event. Key: (event_id, idx)
CREATE TABLE IF NOT EXISTS commands (
  event_id INTEGER NOT NULL REFERENCES events(id),
  idx INTEGER NOT NULL,
  rule TEXT, path TEXT, line INTEGER, code TEXT, n_captures INTEGER,
  kind TEXT NOT NULL,            -- see classify.py
  PRIMARY KEY (event_id, idx)
);
CREATE INDEX IF NOT EXISTS commands_rule ON commands(rule);
CREATE INDEX IF NOT EXISTS commands_kind ON commands(kind);

-- one row per recordings/parrot/*.json. Key: file (name embeds the timestamp)
CREATE TABLE IF NOT EXISTS parrot_events (
  file TEXT PRIMARY KEY,
  ts TEXT, day TEXT, schema_version TEXT,
  action_type TEXT,              -- repeat | reverse
  command_trigger TEXT, command_display TEXT, capture_type TEXT,
  opposite_exists INTEGER, opposite_trigger TEXT, opposite_reversible INTEGER,
  app_name TEXT, microphone TEXT, success INTEGER, parrot_confidence REAL
);
CREATE INDEX IF NOT EXISTS parrot_day ON parrot_events(day);

-- Old audio-file indexes (2023-08 .. 2026-01). One row per heard phrase; no rule info.
-- Key: (src, src_id); file_key (flac basename) de-duplicates across the two dbs.
CREATE TABLE IF NOT EXISTS legacy_recordings (
  id INTEGER PRIMARY KEY,
  src TEXT NOT NULL, src_id INTEGER NOT NULL, file_key TEXT NOT NULL,
  ts TEXT NOT NULL, day TEXT NOT NULL, n_words INTEGER NOT NULL,
  UNIQUE (src, src_id), UNIQUE (file_key)
);
CREATE INDEX IF NOT EXISTS legacy_day ON legacy_recordings(day);

-- Dictation across tools. Key: (source, source_id).
--   tool   = whisper | handy | talon
--   source = superwhisper | opensuperwhisper | handy | talon_voice
CREATE TABLE IF NOT EXISTS dictations (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL, day TEXT NOT NULL,
  tool TEXT NOT NULL, source TEXT NOT NULL, source_id TEXT NOT NULL,
  n_words INTEGER NOT NULL, duration_s REAL, app TEXT,
  UNIQUE (source, source_id)
);
CREATE INDEX IF NOT EXISTS dictations_day ON dictations(day);

-- PRIVATE. Every piece of dictated / heard text lives here and nowhere else.
--   owner = event (talon phrase) | dictation (whisper/handy text) | legacy (heard phrase)
CREATE TABLE IF NOT EXISTS private_text (
  owner TEXT NOT NULL, owner_id INTEGER NOT NULL,
  text TEXT, text_alt TEXT,      -- text_alt: post-processed / LLM version when present
  PRIMARY KEY (owner, owner_id)
);

-- what each source looked like at the last import (path, range, count)
CREATE TABLE IF NOT EXISTS source_inventory (
  name TEXT PRIMARY KEY, path TEXT NOT NULL, kind TEXT NOT NULL,
  first_ts TEXT, last_ts TEXT, rows_in_source INTEGER, rows_new INTEGER,
  status TEXT NOT NULL, note TEXT, imported_at TEXT NOT NULL
);
"""


def assert_safe_out(path):
    real = os.path.realpath(path)
    for p in PROTECTED:
        rp = os.path.realpath(p)
        if real == rp or real.startswith(rp + os.sep):
            sys.exit("refusing to write under read-only source tree: " + rp)


def connect(path=DEFAULT_DB, create=True):
    """Open (creating if needed) the output db read-write."""
    path = os.path.abspath(path)
    assert_safe_out(path)
    if not create and not os.path.exists(path):
        raise ValueError(
            "no history index on this computer; run `voice-history install`"
        )
    d = os.path.dirname(path)
    os.makedirs(d, mode=0o700, exist_ok=True)
    new = not os.path.exists(path)
    db = sqlite3.connect(path, timeout=30)
    if new:
        os.chmod(path, 0o600)  # holds dictated text: owner-only
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(SCHEMA)
    db.execute(
        "INSERT OR IGNORE INTO meta VALUES ('schema_version', ?)",
        (str(SCHEMA_VERSION),),
    )
    db.commit()
    return db


@contextmanager
def alone(path):
    """Waits for, then holds off, every other import and delete.

    An import that read an app's history just before a delete would put the phrase back after it.
    """
    with open(Path(path).with_name("lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def connect_ro(path=DEFAULT_DB):
    """Open the output db read-only."""
    path = os.path.abspath(path)
    if not os.path.exists(path):
        raise ValueError(
            "no history index on this computer; run `voice-history install`"
        )
    return sqlite3.connect(f"file:{quote(path)}?mode=ro", uri=True, timeout=30)


class SourceDb:
    """A source sqlite db opened read-only. If a plain read-only open fails (locked
    WAL, unreadable -shm) falls back to reading a temp *copy*; the source is only
    ever read."""

    def __init__(self, path):
        self.path = path
        self._tmp = None
        try:
            self.conn = sqlite3.connect(
                f"file:{quote(path)}?mode=ro", uri=True, timeout=10
            )
            self.conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
        except sqlite3.Error:
            self._tmp = tempfile.mkdtemp(prefix="voice-history-src-")
            dst = os.path.join(self._tmp, os.path.basename(path))
            for suffix in ("", "-wal", "-shm"):
                if os.path.exists(path + suffix):
                    shutil.copy2(path + suffix, dst + suffix)
            self.conn = sqlite3.connect(dst)

    def close(self):
        self.conn.close()
        if self._tmp:
            shutil.rmtree(self._tmp, ignore_errors=True)
