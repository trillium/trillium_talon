"""Idempotent, incremental importers. An import only reads its sources; erase.py deletes.

Reruns are safe: every insert is INSERT OR IGNORE on the natural key (ts + source +
index, or the source's own id). Source rows that later vanish (an app pruning its
history) are never deleted here, so this db becomes the long-term archive.

Opened under ~/.talon: command_history.jsonl, parrot/*.json and the old recordings.db.
"""

import glob
import hashlib
import json
import os
import sqlite3
from datetime import datetime, timezone

from . import classify
from .db import HOME, SourceDb
from .query import audio_phrase


class Sources:
    """Where each source lives. Override the home dir (tests) via Sources(home=...)."""

    def __init__(self, home=HOME):
        self.home = home
        self.talon_rec = os.path.join(home, ".talon", "recordings")
        self.talon_jsonl = os.path.join(self.talon_rec, "command_history.jsonl")
        self.talon_parrot = os.path.join(self.talon_rec, "parrot")
        self.scope_probe = os.path.join(home, ".talon", "scope_probe.phrases.jsonl")
        self.legacy_recordings_db = os.path.join(
            home, ".talon", "recordings_db", "recordings.db"
        )
        self.legacy_talon_recordings_db = os.path.join(
            home, "code", "talon_recordings_db", "talon_recordings.db"
        )
        app = os.path.join(home, "Library", "Application Support")
        self.handy = os.path.join(app, "com.pais.handy", "history.db")
        self.opensuperwhisper = os.path.join(
            app, "ru.starmel.OpenSuperWhisper", "recordings.sqlite"
        )
        self.superwhisper = os.path.join(
            app, "superwhisper", "database", "superwhisper.sqlite"
        )


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def utc_to_local_iso(s):
    """'2026-10-11 18:52:49.484' / '2026-01-30T01:46:26.484Z' (UTC) -> local naive ISO seconds."""
    s = s.strip().replace("Z", "").replace("T", " ")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        dt = datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S")
    return (
        # /usr/bin/python3, which launchd and Talon run this with, is 3.9: no datetime.UTC.
        dt.replace(tzinfo=timezone.utc)  # noqa: UP017
        .astimezone()
        .replace(tzinfo=None)
        .isoformat(timespec="seconds")
    )


def epoch_to_local_iso(sec):
    return datetime.fromtimestamp(sec).isoformat(timespec="seconds")


def n_words_of(text):
    return len(text.split()) if text else 0


class Result:
    def __init__(self, name, path, kind):
        self.name, self.path, self.kind = name, path, kind
        self.rows_in_source = 0
        self.rows_new = 0
        self.first_ts = self.last_ts = None
        self.status = "ok"
        self.note = ""

    def see(self, ts):
        if ts:
            if self.first_ts is None or ts < self.first_ts:
                self.first_ts = ts
            if self.last_ts is None or ts > self.last_ts:
                self.last_ts = ts

    def missing(self, why="not found"):
        self.status, self.note = "missing", why
        return self

    def save(self, db):
        db.execute(
            "INSERT OR REPLACE INTO source_inventory VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                self.name,
                self.path,
                self.kind,
                self.first_ts,
                self.last_ts,
                self.rows_in_source,
                self.rows_new,
                self.status,
                self.note,
                now_iso(),
            ),
        )


# ---------------------------------------------------------------- Talon jsonl


def head_hash(path):
    with open(path, "rb") as f:
        return hashlib.sha1(f.read(4096)).hexdigest()


def _iter_complete_lines(path, offset):
    """Yield (line, end_offset) for complete (newline-terminated) lines from offset.
    A trailing partial line (Talon mid-write) is left for the next run."""
    with open(path, "rb") as f:
        f.seek(offset)
        pos = offset
        for raw in f:
            if not raw.endswith(b"\n"):
                return
            pos += len(raw)
            yield raw, pos


def parse_event(d):
    ctx = d.get("context") or {}
    app = ctx.get("app") or {}
    win = ctx.get("window") or {}
    snd = d.get("sound") or d.get("parrot") or {}
    ph = d.get("phrase")
    if isinstance(ph, dict):  # v1.x rows: phrase = {words, text}
        phrase, words = ph.get("text"), ph.get("words") or []
        cmds = [d["command"]] if d.get("command") else []
    else:
        phrase, words = ph, d.get("words") or []
        cmds = d.get("commands") or []
    return {
        "ts": d["timestamp"],
        "source": d.get("source") or "legacy",
        "schema_version": d.get("version"),
        "sound_name": snd.get("name") or snd.get("sound"),
        "sound_confidence": snd.get("confidence"),
        "sound_action": snd.get("action"),
        "n_words": len(words),
        "n_commands": len(cmds),
        "phrase": phrase,
        "app_name": app.get("name"),
        "app_bundle": app.get("bundle"),
        "window_id": win.get("id"),
        "microphone": ctx.get("microphone"),
        "hostname": ctx.get("hostname"),
        "modes": json.dumps(ctx.get("mode") or []),
        "n_tags": len(ctx.get("tags") or []),
        "success": int((d.get("metadata") or {}).get("success", 1)),
    }, cmds


def import_talon_events(db, src, full=False):
    path = src.talon_jsonl
    res = Result("talon_command_history", path, "talon-jsonl")
    if not os.path.exists(path):
        return res.missing()
    size = os.path.getsize(path)
    head = head_hash(path)
    row = db.execute(
        "SELECT byte_offset, size, head_hash FROM import_state WHERE source=?", (path,)
    ).fetchone()
    offset = 0
    if row and not full and row[2] == head and row[1] <= size and row[0] <= size:
        offset = row[0]  # same file, only appended: resume
    seen = {}  # (ts, source) -> next seq within this run
    last_pos = offset
    bad = 0
    for raw, pos in _iter_complete_lines(path, offset):
        last_pos = pos
        try:
            d = json.loads(raw)
            ev, cmds = parse_event(d)
        except (ValueError, KeyError, TypeError):
            bad += 1
            continue
        if not ev["phrase"]:
            continue  # erase.py blanked it
        k = (ev["ts"], ev["source"])
        seq = seen.get(k, 0)
        seen[k] = seq + 1
        ts = ev["ts"]
        cur = db.execute(
            """INSERT OR IGNORE INTO events (ts, seq, source, day, hour, schema_version, sound_name,
                sound_confidence, sound_action, n_words, n_commands, app_name, app_bundle, window_id,
                microphone, hostname, modes, n_tags, success) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                ts,
                seq,
                ev["source"],
                ts[:10],
                int(ts[11:13]),
                ev["schema_version"],
                ev["sound_name"],
                ev["sound_confidence"],
                ev["sound_action"],
                ev["n_words"],
                ev["n_commands"],
                ev["app_name"],
                ev["app_bundle"],
                ev["window_id"],
                ev["microphone"],
                ev["hostname"],
                ev["modes"],
                ev["n_tags"],
                ev["success"],
            ),
        )
        if cur.rowcount:
            res.rows_new += 1
            eid = cur.lastrowid
        else:
            eid = db.execute(
                "SELECT id FROM events WHERE ts=? AND source=? AND seq=?",
                (ts, ev["source"], seq),
            ).fetchone()[0]
        res.rows_in_source += 1
        res.see(ts)
        is_dictation = False
        for i, c in enumerate(cmds):
            rule, cpath = c.get("rule"), c.get("path")
            kind = classify.classify(rule, cpath)
            if kind == "Dictation (raw prose)" and "raw_prose" in (rule or ""):
                is_dictation = True
            db.execute(
                "INSERT OR IGNORE INTO commands VALUES (?,?,?,?,?,?,?,?)",
                (
                    eid,
                    i,
                    rule,
                    cpath,
                    c.get("line"),
                    c.get("code"),
                    len(c.get("captures") or []),
                    kind,
                ),
            )
        db.execute(
            "INSERT OR IGNORE INTO private_text (owner, owner_id, text) VALUES ('event', ?, ?)",
            (eid, ev["phrase"]),
        )
        if is_dictation and ev["source"] in ("voice", "phone"):
            db.execute(
                """INSERT OR IGNORE INTO dictations (ts, day, tool, source, source_id, n_words, app)
                    VALUES (?,?,?,?,?,?,?)""",
                (
                    ts,
                    ts[:10],
                    "talon",
                    "talon_voice",
                    f"{ts}#{seq}",
                    ev["n_words"],
                    ev["app_name"],
                ),
            )
    db.execute(
        "INSERT OR REPLACE INTO import_state VALUES (?,?,?,?,?)",
        (path, last_pos, size, head, now_iso()),
    )
    if offset:  # incremental: report whole-source range from the db
        r = db.execute("SELECT min(ts), max(ts), count(*) FROM events").fetchone()
        res.first_ts, res.last_ts, res.rows_in_source = r
    if bad:
        res.note = f"{bad} unparseable lines skipped"
    return res


def reclassify(db):
    """Recompute commands.kind for every row (used when the classifier changes)."""
    rows = db.execute("SELECT rowid, rule, path FROM commands").fetchall()
    db.executemany(
        "UPDATE commands SET kind=? WHERE rowid=?",
        [(classify.classify(r, p), rid) for rid, r, p in rows],
    )
    return len(rows)


# ---------------------------------------------------------------- Talon parrot


def import_parrot(db, src):
    res = Result("talon_parrot_json", src.talon_parrot, "talon-parrot-json")
    if not os.path.isdir(src.talon_parrot):
        return res.missing()
    have = {r[0] for r in db.execute("SELECT file FROM parrot_events")}
    files = glob.glob(os.path.join(src.talon_parrot, "*.json"))
    res.rows_in_source = len(files)
    bad = 0
    for fp in files:
        name = os.path.basename(fp)
        if name in have:
            continue
        try:
            with open(fp) as f:
                d = json.load(f)
        except (OSError, ValueError):
            bad += 1
            continue
        cmd, cap = d.get("command") or {}, d.get("capture") or {}
        opp, ctx = d.get("opposite") or {}, d.get("context") or {}
        ts = d.get("timestamp") or ""
        cur = db.execute(
            "INSERT OR IGNORE INTO parrot_events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                name,
                ts,
                ts[:10],
                d.get("version"),
                d.get("action_type"),
                cmd.get("trigger"),
                cmd.get("display"),
                cap.get("type"),
                int(bool(opp.get("exists"))),
                opp.get("trigger"),
                int(bool(opp.get("reversible"))),
                (ctx.get("app") or {}).get("name"),
                ctx.get("microphone"),
                int(bool((d.get("metadata") or {}).get("success", 1))),
                d.get("parrot_confidence"),
            ),
        )
        res.rows_new += cur.rowcount
    r = db.execute(
        "SELECT min(ts), max(ts) FROM parrot_events WHERE ts != ''"
    ).fetchone()
    res.first_ts, res.last_ts = r
    if bad:
        res.note = f"{bad} unreadable files skipped"
    return res


# ---------------------------------------------------------------- legacy audio-index dbs


def _import_legacy(db, name, path, table, id_col, ts_col, src_label):
    res = Result(name, path, "talon-legacy-db")
    if not os.path.exists(path):
        return res.missing()
    # 280,000 rows that no longer grow: read again only when the file changes.
    found = os.stat(path)
    state = (path, found.st_size, found.st_size, str(found.st_mtime_ns))
    if db.execute(
        "SELECT 1 FROM import_state WHERE source=? AND byte_offset=? AND size=? AND head_hash=?",
        state,
    ).fetchone():
        return None
    sdb = SourceDb(path)
    try:
        rows = sdb.conn.execute(
            f"SELECT {id_col}, {ts_col}, filepath FROM {table} ORDER BY {id_col}"
        ).fetchall()
    finally:
        sdb.close()
    res.rows_in_source = len(rows)
    have = {
        key: (row_id, label)
        for key, row_id, label in db.execute(
            "SELECT file_key, id, src FROM legacy_recordings"
        )
    }
    dup = 0
    for sid, ts_raw, fpath in rows:
        ts = utc_to_local_iso(ts_raw)
        res.see(ts)
        key = os.path.basename(fpath)
        # Not command_name: 14,000 rows hold a one-word label there, not what was said.
        phrase = audio_phrase(key)
        row_id, label = have.get(key, (None, src_label))
        if row_id is None:
            cur = db.execute(
                """INSERT OR IGNORE INTO legacy_recordings (src, src_id, file_key, ts, day, n_words)
                    VALUES (?,?,?,?,?,?)""",
                (src_label, sid, key, ts, ts[:10], n_words_of(phrase)),
            )
            if not cur.rowcount:
                continue  # its id is another file's now
            row_id = cur.lastrowid
            have[key] = (row_id, src_label)
            res.rows_new += 1
        elif label != src_label:
            dup += 1  # same flac already imported from the other db (not a plain rerun)
        db.execute(
            """INSERT INTO private_text (owner, owner_id, text) VALUES ('legacy', ?, ?)
                ON CONFLICT DO UPDATE SET text = excluded.text WHERE text IS NOT excluded.text""",
            (row_id, phrase),
        )
    if dup:
        res.note = f"{dup} rows already present (same flac name in another source)"
    db.execute(
        "INSERT OR REPLACE INTO import_state VALUES (?,?,?,?,?)", (*state, now_iso())
    )
    return res


def import_legacy_talon_recordings(db, src):
    # newest/superset first so the older db's rows are recognised as duplicates
    return _import_legacy(
        db,
        "talon_recordings_db",
        src.legacy_talon_recordings_db,
        "recordings",
        "id",
        "modified_at",
        "talon_recordings.db",
    )


def import_legacy_recordings(db, src):
    return _import_legacy(
        db,
        "talon_recordings_db_old",
        src.legacy_recordings_db,
        "recordings",
        "id",
        "last_modified",
        "recordings.db",
    )


# ---------------------------------------------------------------- dictation apps


def _insert_dictation(
    db, res, ts, tool, source, source_id, n_words, duration, app, text, alt=None
):
    cur = db.execute(
        """INSERT OR IGNORE INTO dictations (ts, day, tool, source, source_id, n_words, duration_s, app)
            VALUES (?,?,?,?,?,?,?,?)""",
        (ts, ts[:10], tool, source, str(source_id), n_words, duration, app),
    )
    res.see(ts)
    if cur.rowcount:
        res.rows_new += 1
        db.execute(
            "INSERT OR IGNORE INTO private_text (owner, owner_id, text, text_alt) VALUES ('dictation',?,?,?)",
            (cur.lastrowid, text, alt),
        )


def import_handy(db, src):
    res = Result("handy", src.handy, "dictation-app")
    if not os.path.exists(src.handy):
        return res.missing()
    sdb = SourceDb(src.handy)
    try:
        rows = sdb.conn.execute(
            "SELECT id, timestamp, transcription_text, post_processed_text FROM transcription_history"
        ).fetchall()
    finally:
        sdb.close()
    res.rows_in_source = len(rows)
    for rid, ts, text, post in rows:  # no duration column; audio is never opened
        _insert_dictation(
            db,
            res,
            epoch_to_local_iso(ts),
            "handy",
            "handy",
            rid,
            n_words_of(text),
            None,
            None,
            text,
            post,
        )
    return res


def import_opensuperwhisper(db, src):
    res = Result("opensuperwhisper", src.opensuperwhisper, "dictation-app")
    if not os.path.exists(src.opensuperwhisper):
        return res.missing()
    sdb = SourceDb(src.opensuperwhisper)
    try:
        rows = sdb.conn.execute(
            "SELECT id, timestamp, transcription, duration FROM recordings WHERE status='completed'"
        ).fetchall()
    finally:
        sdb.close()
    res.rows_in_source = len(rows)
    for rid, ts, text, dur in rows:
        _insert_dictation(
            db,
            res,
            utc_to_local_iso(ts),
            "whisper",
            "opensuperwhisper",
            rid,
            n_words_of(text),
            dur,
            None,
            text,
        )
    return res


def import_superwhisper(db, src):
    res = Result("superwhisper", src.superwhisper, "dictation-app")
    if not os.path.exists(src.superwhisper):
        return res.missing()
    sdb = SourceDb(src.superwhisper)
    try:
        # text from the fts content table (plain table; avoids needing the fts5 module)
        rows = sdb.conn.execute(
            """SELECT r.id, r.datetime, r.duration, r.rawWordCount, r.llmWordCount, s.appName,
                c.c2, c.c3, c.c1 FROM recording r
                LEFT JOIN recording_stat_lines s ON s.folderName = r.folderName
                LEFT JOIN recording_fts_content c ON c.c0 = r.id"""
        ).fetchall()
    finally:
        sdb.close()
    res.rows_in_source = len(rows)
    for rid, dt, dur, raw_wc, llm_wc, app, raw, result, llm in rows:
        text = raw or result or llm or ""
        alt = result if result and result != raw else None
        # SuperWhisper stores duration in milliseconds (320 words / 145574 -> 145 s)
        _insert_dictation(
            db,
            res,
            utc_to_local_iso(dt),
            "whisper",
            "superwhisper",
            rid,
            raw_wc or llm_wc or n_words_of(text),
            (dur or 0) / 1000.0,
            app or None,
            text,
            alt,
        )
    return res


# ---------------------------------------------------------------- orchestration

STEPS = [
    ("talon events", import_talon_events),
    ("talon parrot", import_parrot),
    ("legacy talon_recordings.db", import_legacy_talon_recordings),
    ("legacy recordings.db", import_legacy_recordings),
    ("handy", import_handy),
    ("opensuperwhisper", import_opensuperwhisper),
    ("superwhisper", import_superwhisper),
]


# The sources that grow while you work; a search reads these first, so it is never behind.
LIVE = (import_talon_events, import_handy)


def run_import(db, src, full=False, log=print, only=None):
    """Run every importer; one failing source never blocks the rest. Returns [Result]."""
    results = []
    for label, fn in STEPS:
        if only and fn not in only:
            continue
        try:
            res = fn(db, src, full=full) if fn is import_talon_events else fn(db, src)
        except (sqlite3.Error, OSError, PermissionError) as e:
            res = Result(label, "?", "error")
            res.status, res.note = "error", f"{type(e).__name__}: {e}"
        if res is None:
            continue
        res.save(db)
        db.commit()
        days = f"{(res.first_ts or '')[:10]}..{(res.last_ts or '')[:10]}"
        log(
            f"{res.name:<28} {res.status:<8} new {res.rows_new:<7}"
            + f" of {res.rows_in_source:<7} {days} {res.note}"
        )
        results.append(res)
    stored = db.execute(
        "SELECT value FROM meta WHERE key='classifier_version'"
    ).fetchone()
    if stored is None or stored[0] != classify.CLASSIFIER_VERSION:
        if stored is not None:
            reclassify(db)
        db.execute(
            "INSERT OR REPLACE INTO meta VALUES ('classifier_version', ?)",
            (classify.CLASSIFIER_VERSION,),
        )
    db.execute("INSERT OR REPLACE INTO meta VALUES ('last_import', ?)", (now_iso(),))
    db.commit()
    return results
