"""Delete phrases from the index and from every place the index reads them from.

Deleting from the index alone would not last, because the next import would read the phrase
again. So each place below loses it too: Talon's history, its per-phrase files, its audio (the
file name is the phrase), the scope probe's log, the old audio indexes and the dictation apps.

`sweep(..., apply=False)` counts with the same code that deletes, so the count a person agrees
to is the count that goes. Counts only: nothing here returns or logs a phrase.
"""

import bisect
import json
import os
import re
import sqlite3
from collections import Counter
from datetime import datetime
from pathlib import Path

from .importer import epoch_to_local_iso, parse_event, utc_to_local_iso
from .query import ascii_part, audio_phrase, plain

# Talon saves a phrase's audio when the phrase ends; the log line follows within this time.
AUDIO_SECONDS = 20
_JSON_DAY = re.compile(rb'"(?:ts|timestamp)": ?"(\d{4}-\d\d-\d\d)')


def sweep(db, src, query, apply=False):
    """`({place: number matching}, [places it could not read])`, deleted when `apply`."""
    if not query:
        raise ValueError("a deletion needs a word, a day or an app")
    said = []  # (time, words) of each matching Talon phrase, to find its audio by
    counts, problems = Counter(), []
    counts["Talon's history"] = _jsonl(
        src.talon_jsonl, query, _read_event, _blank_event, apply, said
    )
    counts["Talon's file for each phrase"] = _json_files(
        Path(src.talon_rec, "commands"), query, _read_event, apply, said
    ) + _json_files(Path(src.talon_parrot), query, _read_parrot, apply, said)
    counts["The scope probe's log"] = _jsonl(
        src.scope_probe, query, _read_probe, _blank_probe, apply, said
    )
    counts["Talon's audio"] = _audio(src.talon_rec, query, apply, said)
    for store in _stores(src):
        try:
            counts[store["label"]] += _store(store, query, apply)
        except sqlite3.Error as error:
            # Busy, or an app update renamed a table: the phrase is still there, so say so.
            problems.append(f"{store['label']}: {error}")
    counts["The search index"] = _index(db, query, apply)
    return {place: n for place, n in counts.items() if n}, problems


# ------------------------------------------------------------------ logs Talon appends to


def _read_event(d):
    event, _ = parse_event(d)
    return event["ts"], [event["phrase"]], (event["app_name"], event["app_bundle"])


def _blank_event(d):
    """Keeps the time, app and source, which the stream counters read, and none of the words."""
    old = isinstance(d.get("phrase"), dict)
    kept = {
        k: d[k]
        for k in ("version", "action_type", "source", "timestamp", "sound", "metadata")
        if k in d
    }
    return {
        **kept,
        "phrase": {"words": [], "text": ""} if old else "",
        "words": [],
        "commands": [],
        "context": {"app": (d.get("context") or {}).get("app") or {}},
    }


def _read_probe(d):
    focused = d.get("focused") or {}
    texts = [
        " ".join(map(str, d.get("words") or [])),
        d.get("phrase_repr"),
        *map(str, d.get("parsed") or []),
    ]
    return d["ts"], texts, (focused.get("name"), focused.get("bundle"))


def _blank_probe(d):
    return {"ts": d["ts"], "corr": d.get("corr"), "words": [], "parsed": []}


def _jsonl(path, query, read, blank, apply, said):
    """Blank matching lines in place.

    Talon appends to these files while this runs. Writing a new file and swapping it in would
    lose a phrase said meanwhile, and would move the import's byte offset. Overwriting a line
    with a shorter record padded with spaces does neither.
    """
    if not os.path.exists(path):
        return 0
    part = ascii_part(query.words).encode()
    found = 0
    with open(path, "r+b" if apply else "rb") as f:
        position = 0
        for raw in iter(f.readline, b""):
            start, position = position, position + len(raw)
            if not raw.endswith(b"\n"):
                break  # Talon is still writing this one
            if part and part not in raw.lower():
                continue
            days = [day.decode() for day in _JSON_DAY.findall(raw)]
            if days and not any(map(query.has_day, days)):
                continue
            try:
                record = json.loads(raw)
                ts, texts, apps = read(record)
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            if not any(texts) or not query.matches(texts, ts[:10], apps):
                continue
            found += 1
            said.append((_seconds(ts), plain(texts[0])))
            if apply:
                room = len(raw) - 1
                line = json.dumps(blank(record)).encode()
                if len(line) > room:
                    line = b"{}"
                f.seek(start)
                f.write(line.ljust(room))
                f.flush()
                f.seek(position)
    return found


# ------------------------------------------------------------------ one file per phrase


def _read_parrot(d):
    context = d.get("context") or {}
    app = context.get("app") or {}
    texts = list(
        _strings([d.get(k) for k in ("command", "phrase", "capture", "opposite")])
    )
    return d["timestamp"], texts, (app.get("name"), app.get("bundle"))


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        yield from _strings(list(value.values()))
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _json_files(folder, query, read, apply, said):
    found = 0
    for path in folder.rglob("*.json"):
        try:
            ts, texts, apps = read(json.loads(path.read_text()))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
        if query.matches(texts, ts[:10], apps):
            found += 1
            said.append((_seconds(ts), plain(texts[0] if texts else "")))
            if apply:
                path.unlink(missing_ok=True)
    return found


# ------------------------------------------------------------------ audio


def _audio(folder, query, apply, said):
    """Talon names a phrase's audio file with the phrase, cut when it is long."""
    said = sorted(said)
    times = [when for when, _ in said]
    found = 0
    for root, _, names in os.walk(folder):
        for name in names:
            # A phone snippet is a sound the phone recorded on purpose, not a phrase.
            if not name.endswith(".flac") or name.startswith("phone-snippet-"):
                continue
            path = os.path.join(root, name)
            heard = plain(audio_phrase(name))
            if not (
                _audio_matches(path, heard, query)
                or _belongs(path, heard, said, times, query)
            ):
                continue
            found += 1
            if apply:
                os.unlink(path)
    return found


def _audio_matches(path, heard, query):
    if query.app or not query.has_words(heard):
        return False
    if not (query.since or query.until):
        return True
    return query.has_day(epoch_to_local_iso(os.path.getmtime(path))[:10])


def _belongs(path, heard, said, times, query):
    """Audio of a phrase already found, by time and name: its name was cut, or an app was asked."""
    if not said or not heard or not (query.app or len(heard) > 150):
        return False
    when = os.path.getmtime(path)
    at = bisect.bisect_left(times, when - AUDIO_SECONDS)
    while at < len(said) and times[at] <= when + AUDIO_SECONDS:
        if said[at][1].startswith(heard):
            return True
        at += 1
    return False


def _seconds(ts):
    return datetime.fromisoformat(ts).timestamp()


# ------------------------------------------------------------------ other programs' databases


def _stores(src):
    app_support = Path(src.home, "Library", "Application Support")
    audio_index = {
        "label": "The old audio indexes",
        "table": "recordings",
        "key": "id",
        "texts": ("filepath",),
        "read": audio_phrase,
        "ts": utc_to_local_iso,
    }
    return [
        {
            "label": "Handy",
            "path": src.handy,
            "table": "transcription_history",
            "key": "id",
            "when": "timestamp",
            "ts": epoch_to_local_iso,
            "texts": ("transcription_text", "post_processed_text"),
            "audio": ("file_name", app_support / "com.pais.handy" / "recordings"),
        },
        {
            "label": "OpenSuperWhisper",
            "path": src.opensuperwhisper,
            "table": "recordings",
            "key": "id",
            "when": "timestamp",
            "ts": utc_to_local_iso,
            "texts": ("transcription",),
            "audio": (
                "fileName",
                app_support / "ru.starmel.OpenSuperWhisper" / "recordings",
            ),
        },
        {
            "label": "SuperWhisper",
            "path": src.superwhisper,
            "table": """recording r
                LEFT JOIN recording_stat_lines s ON s.folderName = r.folderName
                LEFT JOIN recording_fts_content c ON c.c0 = r.id""",
            "key": "r.id",
            "when": "r.datetime",
            "ts": utc_to_local_iso,
            "texts": ("c.c1", "c.c2", "c.c3"),
            "app": "s.appName",
            # Its own trigger drops the row from the full-text table; optimize drops the words.
            "delete": (
                """DELETE FROM recording_stat_lines WHERE folderName =
                    (SELECT folderName FROM recording WHERE id = ?)""",
                "DELETE FROM recording WHERE id = ?",
            ),
            "after": "INSERT INTO recording_fts(recording_fts) VALUES ('optimize')",
        },
        {
            **audio_index,
            "path": src.legacy_talon_recordings_db,
            "when": "modified_at",
        },
        {**audio_index, "path": src.legacy_recordings_db, "when": "last_modified"},
        {
            **audio_index,
            "path": src.legacy_talon_recordings_db,
            "table": "parrot_recordings",
            "read": lambda text: text,
            "when": "timestamp",
            "ts": str,
            "texts": (
                "phrase_text",
                "command_trigger",
                "command_display",
                "raw_capture",
            ),
            "app": "app_name",
        },
    ]


def _store(store, query, apply):
    if not os.path.exists(store["path"]):
        return 0
    audio_column, audio_folder = store.get("audio", ("NULL", None))
    read = store.get("read", lambda text: text)
    columns = [
        store["key"],
        store["when"],
        store.get("app", "NULL"),
        audio_column,
        *store["texts"],
    ]
    # Not read-only even to count: that cannot open a database whose -wal file is gone.
    address = f"{Path(store['path']).as_uri()}?mode=rw"
    db = sqlite3.connect(address, timeout=30, uri=True)
    try:
        rows = db.execute(f"SELECT {', '.join(columns)} FROM {store['table']}")
        matching = [
            (key, audio)
            for key, when, app, audio, *texts in rows
            if query.matches(map(read, texts), store["ts"](when)[:10], (app,))
        ]
        if apply and matching:
            statements = store.get(
                "delete", (f"DELETE FROM {store['table']} WHERE {store['key']} = ?",)
            )
            with db:
                for statement in statements:
                    db.executemany(statement, [(key,) for key, _ in matching])
                if "after" in store:
                    db.execute(store["after"])
            _leave_no_trace(db)
            for _, audio in matching:
                if audio:
                    Path(audio_folder, Path(audio).name).unlink(missing_ok=True)
    finally:
        db.close()
    return len(matching)


# ------------------------------------------------------------------ the index


def _index(db, query, apply):
    tables = (
        ("events", "event", "e.app_name, e.app_bundle"),
        ("dictations", "dictation", "e.app, NULL"),
        ("legacy_recordings", "legacy", "NULL, NULL"),
    )
    found = 0
    for table, owner, apps in tables:
        ids = [
            (row_id,)
            for row_id, day, name, bundle, text, alt in db.execute(
                f"""SELECT e.id, e.day, {apps}, p.text, p.text_alt FROM {table} e
                    JOIN private_text p ON p.owner = ? AND p.owner_id = e.id""",
                (owner,),
            )
            if query.matches((text, alt), day, (name, bundle))
        ]
        found += len(ids)
        if apply:
            if table == "events":
                db.executemany(
                    """DELETE FROM dictations WHERE source = 'talon_voice' AND source_id =
                        (SELECT ts || '#' || seq FROM events WHERE id = ?)""",
                    ids,
                )
                db.executemany("DELETE FROM commands WHERE event_id = ?", ids)
            db.executemany(
                f"DELETE FROM private_text WHERE owner = '{owner}' AND owner_id = ?",
                ids,
            )
            db.executemany(f"DELETE FROM {table} WHERE id = ?", ids)
    files = [
        (file,)
        for file, ts, app, *texts in db.execute(
            """SELECT file, ts, app_name, command_trigger, command_display, opposite_trigger
                FROM parrot_events"""
        )
        if query.matches(texts, (ts or "")[:10], (app,))
    ]
    if apply:
        db.executemany("DELETE FROM parrot_events WHERE file = ?", files)
        db.commit()
        _leave_no_trace(db)
    return found


def _leave_no_trace(db):
    """SQLite leaves deleted text in the file's free space, and the app's own old deletions too."""
    db.execute("VACUUM")
    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
