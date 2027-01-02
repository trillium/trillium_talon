"""The private history of what was said to Talon: search it, keep it current, delete from it.

Intent, from the ask: find anything said to Talon by word, date or app, on this computer only;
the index stays current; only the owner's account can read it; phrases can be deleted by word or
date; no phrase reaches a log. Every path is under a temporary home.
"""

import fcntl
import json
import os
import sqlite3
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

import pytest
from talon import Clip, actions

from trillium.plugin.voice_history import voice_history, voice_history_panel

SCRIPTS = Path(__file__).resolve().parents[1] / ".scripts"
sys.path.insert(0, str(SCRIPTS))

from voice_history import access, cli, db, erase, importer  # noqa: E402
from voice_history.query import Query, days_of, search  # noqa: E402

SECRET = "maple harbor"


def spoken(
    ts, phrase, app="WezTerm", source="voice", path="user/x/dictation_mode.talon"
):
    """One line as command_logger writes it."""
    return {
        "version": "2.1",
        "action_type": "command",
        "source": source,
        "timestamp": ts,
        "phrase": phrase,
        "words": [{"text": w, "start": 0.1, "end": 0.2} for w in phrase.split()],
        "commands": [
            {
                "phrase": phrase,
                "rule": "<user.raw_prose>",
                "code": "user.dictation_insert(raw_prose)",
                "path": path,
                "line": 3,
                "captures": [{"phrase": phrase, "value": phrase, "name": "raw_prose"}],
            }
        ],
        "context": {
            "app": {"name": app, "bundle": f"com.example.{app.lower()}"},
            "window": {"title": phrase, "id": 155},
            "microphone": "RØDE Connect Stream",
            "mode": ["command"],
            # A real line averages 1,480 bytes. The import's bookmark checks the log's first
            # 4 KB, so with a shorter log every import would start over and hide a bad resume.
            "tags": [f"user.plugin_{n}_active" for n in range(40)],
            "hostname": "laptop",
        },
        "metadata": {"success": True},
    }


def probed(line):
    """The same phrase as plugin/scope_probe writes it."""
    return {
        "ts": line["timestamp"][:23],
        "corr": "1f0c",
        "phrase_repr": repr(line["phrase"]),
        "words": line["phrase"].split(),
        "parsed": [line["phrase"]],
        "focused": line["context"]["app"],
    }


PHRASES = [
    spoken("2026-12-23T09:00:00.000001", f"{SECRET} is the passphrase"),
    spoken(
        "2026-12-23T09:00:03.000001", f"{SECRET} is the passphrase", source="repeat"
    ),
    spoken("2026-12-24T10:00:00.000001", "harbor maple pancakes", app="Google Chrome"),
    spoken("2026-12-25T11:00:00.000001", "Maple Harbor, again", app="Google Chrome"),
]
# Live tables, as read from each app's database on a Mac that uses it.
HANDY = """CREATE TABLE transcription_history (id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_name TEXT NOT NULL, timestamp INTEGER NOT NULL, saved BOOLEAN NOT NULL DEFAULT 0,
    title TEXT NOT NULL, transcription_text TEXT NOT NULL, post_processed_text TEXT)"""
SUPERWHISPER = """
CREATE TABLE recording (id TEXT PRIMARY KEY, datetime DATETIME NOT NULL, duration DOUBLE,
    rawWordCount INTEGER, llmWordCount INTEGER, folderName TEXT NOT NULL UNIQUE);
CREATE VIRTUAL TABLE recording_fts USING fts5(recordingId, llmResult, rawResult, result,
    tokenize='''porter'' ''unicode61''');
CREATE TRIGGER recording_after_delete AFTER DELETE ON recording BEGIN
    DELETE FROM recording_fts WHERE recordingId = old.id; END;
CREATE TABLE recording_stat_lines (folderName TEXT PRIMARY KEY, appName TEXT NOT NULL);
"""


def database(path, schema, *rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    made = sqlite3.connect(path)
    made.executescript(schema)
    for table, values in rows:
        names = ", ".join(values)
        marks = ", ".join("?" * len(values))
        made.execute(
            f"INSERT INTO {table} ({names}) VALUES ({marks})", list(values.values())
        )
    made.commit()
    made.close()


def audio(path, when):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fLaC")
    at = datetime.fromisoformat(when).timestamp()
    os.utime(path, (at, at))


@pytest.fixture
def home(tmp_path):
    recordings = tmp_path / ".talon" / "recordings"
    (recordings / "commands").mkdir(parents=True)
    (recordings / "parrot").mkdir()
    write_log(tmp_path, PHRASES)
    for line in PHRASES:
        stamp = line["timestamp"].replace("T", "_").replace(":", "-").replace(".", "-")
        name = f"{line['phrase'].replace(' ', '_').lower()}__{stamp}.json"
        (recordings / "commands" / name).write_text(json.dumps(line))
    (recordings / "parrot" / "repeat.json").write_text(
        json.dumps(
            {
                "timestamp": "2026-12-23T09:00:03",
                "version": "1.1",
                "action_type": "repeat",
                "command": {"trigger": "<user.raw_prose>", "display": SECRET},
                "metadata": {"success": True},
            }
        )
    )
    audio(
        recordings / f"2026-12/{SECRET} is the passphrase-7MW9Kqfe.flac",
        PHRASES[0]["timestamp"],
    )
    audio(
        recordings / "2026-12/harbor maple pancakes-aB3_dE-9.flac",
        PHRASES[2]["timestamp"],
    )
    audio(recordings / "phone-snippet-hiss-01.flac", PHRASES[0]["timestamp"])

    apps = tmp_path / "Library" / "Application Support"
    handy = apps / "com.pais.handy"
    database(
        handy / "history.db",
        HANDY,
        *(
            (
                "transcription_history",
                {
                    "file_name": f"handy-{n}.wav",
                    "timestamp": int(datetime(2026, 12, 23, 9, n).timestamp()),
                    "title": "Recording",
                    "transcription_text": text,
                },
            )
            for n, text in ((1, f"Dictated {SECRET}."), (2, "Nothing to see"))
        ),
    )
    audio(handy / "recordings" / "handy-1.wav", "2026-12-23T09:01:00")
    audio(handy / "recordings" / "handy-2.wav", "2026-12-23T09:02:00")
    database(
        apps / "superwhisper" / "database" / "superwhisper.sqlite",
        SUPERWHISPER,
        ("recording", {"id": "u1", "datetime": "2026-07-13 17:00:00.000", "duration": 1500,
                       "rawWordCount": 3, "llmWordCount": 0, "folderName": "1752"}),
        ("recording_fts", {"recordingId": "u1", "llmResult": "", "rawResult": f"old {SECRET}",
                           "result": ""}),
        ("recording_stat_lines", {"folderName": "1752", "appName": "Mail"}),
    )  # fmt: skip
    old = "CREATE TABLE recordings (id INTEGER PRIMARY KEY, command_name TEXT, filepath TEXT, {} TEXT)"
    for path, column in (
        (tmp_path / "code/talon_recordings_db/talon_recordings.db", "modified_at"),
        (tmp_path / ".talon/recordings_db/recordings.db", "last_modified"),
    ):
        database(
            path,
            old.format(column)
            + ";CREATE TABLE parrot_recordings (id INTEGER PRIMARY KEY, timestamp TEXT,"
            + " phrase_text TEXT, command_trigger TEXT, command_display TEXT, raw_capture TEXT,"
            + " app_name TEXT)",
            ("recordings", {"id": 1, "command_name": "dictation",
                            "filepath": f"/r/{SECRET} of old-abc12345.flac",
                            column: "2025-01-02 20:04:05.500000"}),
        )  # fmt: skip
    return tmp_path


def write_log(home, lines):
    text = "".join(json.dumps(line) + "\n" for line in lines)
    (home / ".talon/recordings/command_history.jsonl").write_text(text)
    (home / ".talon/scope_probe.phrases.jsonl").write_text(
        "".join(json.dumps(probed(line)) + "\n" for line in lines)
    )


@pytest.fixture
def src(home):
    return importer.Sources(home=str(home))


@pytest.fixture
def index_path(home):
    return home / "data" / "voice_history" / "voice_history.db"


@pytest.fixture
def index(src, index_path):
    opened = db.connect(str(index_path))
    importer.run_import(opened, src, log=lambda *_: None)
    yield opened
    opened.close()


def found(index, **asked):
    return [
        (r["ts"][:10], r["tool"], r["app"])
        for r in search(index, Query.make(**asked))[1]
    ]


def everything_on_disk(home):
    """Every byte and every file name under the home, as a grep for the phrase would see it."""
    files = [p for p in home.rglob("*") if p.is_file()]
    names = "\n".join(str(p) for p in files).encode()
    return (names + b"".join(p.read_bytes() for p in files)).lower()


# ------------------------------------------------------------------ search


def test_finds_words_in_order_in_talon_and_every_dictation_app(index):
    assert found(index, words="Maple harbor") == [
        ("2026-12-25", "Talon", "Google Chrome"),
        ("2026-12-23", "Handy", ""),
        ("2026-12-23", "Talon", "WezTerm"),  # once: the repeat sound's copy is left out
        ("2026-07-13", "SuperWhisper", "Mail"),
        ("2025-01-02", "Talon", ""),
    ]


def test_an_index_from_before_learns_what_old_audio_says(src, index):
    """It held the old audio index's label for 14,000 phrases, so no search could find them."""
    index.execute("UPDATE private_text SET text = 'dictation' WHERE owner = 'legacy'")
    index.execute("DELETE FROM import_state WHERE source LIKE '%recordings.db'")
    importer.run_import(index, src, log=lambda *_: None)
    assert found(index, words=f"{SECRET} of old") == [("2025-01-02", "Talon", "")]


def test_finds_whole_words_only(index):
    assert found(index, words="harb") == []


@pytest.mark.parametrize(
    "asked",
    [
        {"app": "chrome"},
        {"since": "2026-12-24"},
        {"words": "maple", "since": "2026-12-24"},
    ],
)
def test_finds_by_app_or_day_alone_or_with_words(index, asked):
    assert found(index, **asked) == [
        ("2026-12-25", "Talon", "Google Chrome"),
        ("2026-12-24", "Talon", "Google Chrome"),
    ]


def test_pages_through_every_match(index):
    total, first = search(index, Query.make("maple"), limit=2)
    _, second = search(index, Query.make("maple"), limit=2, offset=2)
    assert total == 6
    assert [r["ts"][:10] for r in first + second] == [
        "2026-12-25",
        "2026-12-24",
        "2026-12-23",
        "2026-12-23",
    ]


def test_a_search_does_not_list_earlier_searches(src, index):
    asked = spoken(
        "2026-12-26T08:00:00.000001",
        f"history search {SECRET}",
        path="user/trillium_talon/trillium/plugin/voice_history/voice_history.talon",
    )
    with open(src.talon_jsonl, "a") as log:
        log.write(json.dumps(asked) + "\n")
    importer.run_import(index, src, log=lambda *_: None)
    assert found(index, words=SECRET)[0][0] == "2026-12-25"


def test_a_phrase_said_to_the_phone_counts_as_said_and_a_simulated_one_does_not(
    src, index
):
    """Asked for when the log began to name both, which it had written as voice until then."""
    with open(src.talon_jsonl, "a") as log:
        for second, source in enumerate(("voice", "phone", "mimic")):
            line = spoken(
                f"2026-12-27T08:00:0{second}.000001", f"lantern {source}", source=source
            )
            log.write(json.dumps(line) + "\n")
    importer.run_import(index, src, log=lambda *_: None)
    listed = search(index, Query.make("lantern"))[1]
    assert [row["text"] for row in listed] == ["lantern phone", "lantern voice"]
    dictated = index.execute(
        "SELECT ts FROM dictations WHERE source = 'talon_voice' AND day = '2026-12-27' ORDER BY ts"
    ).fetchall()
    assert [ts[17:19] for (ts,) in dictated] == ["00", "01"]


@pytest.mark.parametrize(
    "said, days",
    [
        ("today", ("2027-01-01", "2027-01-01")),  # a Friday
        ("yesterday", ("2026-12-31", "2026-12-31")),
        ("monday", ("2026-12-28", "2026-12-28")),
        ("friday", ("2026-12-25", "2026-12-25")),
        ("last week", ("2026-12-21", "2026-12-27")),
        ("last month", ("2026-12-01", "2026-12-31")),
        ("12-24", ("2026-12-24", "2026-12-24")),
        ("2-29", ("2024-02-29", "2024-02-29")),
        ("2026-10-26", ("2026-10-26", "2026-10-26")),
    ],
)
def test_spoken_days(said, days):
    assert days_of(said, today=date(2027, 1, 1)) == days


# ------------------------------------------------------------------ staying current


def test_a_search_reads_what_was_said_since_the_last_import(
    home, src, index_path, index
):
    with open(src.talon_jsonl, "a") as log:
        log.write(
            json.dumps(spoken("2026-12-31T23:59:00.000001", "fresh words")) + "\n"
        )
    answer = ask_as_talon(home, do="search", words="fresh words", limit=5, offset=0)
    assert [row["ts"][:10] for row in answer["rows"]] == ["2026-12-31"]


def test_importing_again_adds_nothing(src, index):
    again = importer.run_import(index, src, log=lambda *_: None)
    full = importer.run_import(index, src, log=lambda *_: None, full=True)
    assert {r.name: r.rows_new for r in again + full if r.rows_new} == {}


def test_a_line_talon_is_still_writing_waits_for_the_next_import(src, index):
    line = json.dumps(spoken("2026-12-31T12:00:00.000001", "half written"))
    with open(src.talon_jsonl, "a") as log:
        log.write(line[:80])
        log.flush()
        importer.run_import(index, src, log=lambda *_: None)
        assert found(index, words="half written") == []
        log.write(line[80:] + "\n")
    importer.run_import(index, src, log=lambda *_: None)
    assert len(found(index, words="half written")) == 1


# ------------------------------------------------------------------ deleting


def test_deleted_words_are_gone_from_every_file_and_stay_gone(home, src, index):
    query = Query.make(SECRET)
    expected, _ = erase.sweep(index, src, query)
    assert expected == {
        "Talon's history": 3,
        "Talon's file for each phrase": 4,
        "The scope probe's log": 3,
        "Talon's audio": 1,
        "Handy": 1,
        "SuperWhisper": 1,
        "The old audio indexes": 2,
        "The search index": 6,
    }
    assert SECRET.encode() in everything_on_disk(home)  # counting deletes nothing

    assert erase.sweep(index, src, query, apply=True) == (expected, [])
    importer.run_import(index, src, log=lambda *_: None, full=True)
    assert found(index, words=SECRET) == []
    assert SECRET.encode() not in everything_on_disk(home)
    assert [r[0] for r in found(index, words="maple")] == ["2026-12-24"]


def test_deleting_a_day_leaves_the_other_days_and_phone_snippets(home, src, index):
    erase.sweep(index, src, Query.make(when="2026-12-23"), apply=True)
    importer.run_import(index, src, log=lambda *_: None, full=True)
    assert [r[0] for r in found(index)] == [
        "2026-12-25",
        "2026-12-24",
        "2026-07-13",
        "2025-01-02",
    ]
    assert sorted(p.name for p in home.rglob("*.flac")) == [
        "harbor maple pancakes-aB3_dE-9.flac",
        "phone-snippet-hiss-01.flac",
    ]
    assert list(home.rglob("handy-*.wav")) == []


def test_deleting_one_app_takes_only_its_audio(home, src, index):
    erase.sweep(index, src, Query.make(app="chrome"), apply=True)
    assert found(index, app="chrome") == []
    left = [p.name for p in (home / ".talon/recordings/2026-12").iterdir()]
    assert left == [f"{SECRET} is the passphrase-7MW9Kqfe.flac"]


def test_a_phrase_said_during_a_delete_is_kept(src, index):
    """Talon appends to the log with its own handle, opened before the delete rewrites lines."""
    with open(src.talon_jsonl, "a") as talon:
        before = os.path.getsize(src.talon_jsonl)
        erase.sweep(index, src, Query.make(SECRET), apply=True)
        assert os.path.getsize(src.talon_jsonl) == before
        talon.write(
            json.dumps(spoken("2026-12-31T12:00:00.000001", "said meanwhile")) + "\n"
        )
    importer.run_import(index, src, log=lambda *_: None)
    assert len(found(index, words="said meanwhile")) == 1


def test_deleted_lines_still_count_in_the_stream_counters(src, index):
    """The stream overlay counts lines by source and time; a delete takes only the words."""
    erase.sweep(index, src, Query.make(SECRET), apply=True)
    lines = map(json.loads, Path(src.talon_jsonl).read_text().splitlines())
    assert [(d["source"], d["timestamp"]) for d in lines] == [
        (p["source"], p["timestamp"]) for p in PHRASES
    ]


def test_a_delete_names_the_app_it_could_not_read(src, index):
    with sqlite3.connect(src.handy) as handy:
        handy.execute("ALTER TABLE transcription_history RENAME TO entries")
    _, problems = erase.sweep(index, src, Query.make(SECRET), apply=True)
    assert [p.split(":")[0] for p in problems] == ["Handy"]


def test_an_hourly_import_never_overlaps_a_delete(src, index, index_path, monkeypatch):
    """An import that read Handy just before a delete would put the phrase back after it."""
    alone = []

    def spy(real):
        def run(*args, **how):
            with open(index_path.with_name("lock"), "w") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    alone.append("open")
                except BlockingIOError:
                    alone.append("held")
            return real(*args, **how)

        return run

    monkeypatch.setattr(importer, "run_import", spy(importer.run_import))
    cli.main(["--db", str(index_path), "import", "--quiet"], src)
    monkeypatch.setattr(erase, "_index", spy(erase._index))
    cli.main(["--db", str(index_path), "delete", *SECRET.split(), "--yes"], src)
    # the import; the delete's own import, its count (reads only) and its delete
    assert alone == ["held", "held", "open", "held"]


@pytest.mark.parametrize(
    "asked",
    [{"app": " "}, {"words": "?!", "when": "2026-12-23"}],
    ids=["nothing", "no letters"],
)
def test_a_delete_that_names_no_words_is_refused_not_widened(home, src, index, asked):
    before = everything_on_disk(home)
    with pytest.raises(ValueError):
        erase.sweep(index, src, Query.make(**asked), apply=True)
    assert everything_on_disk(home) == before


# ------------------------------------------------------------------ privacy


def test_import_closes_the_history_to_other_accounts(home, src, index_path):
    for folder in (
        home / ".talon",
        home / "Library/Application Support/com.pais.handy",
    ):
        folder.chmod(0o755)
    assert cli.main(["--db", str(index_path), "import", "--quiet"], src) == 0
    private = access.private_paths(src, index_path)
    assert {index_path.parent, home / ".talon"} <= set(private)
    assert [p for p in private if p.stat().st_mode & 0o077] == []


@pytest.mark.skipif(sys.platform != "darwin", reason="access lists are macOS's")
def test_import_removes_an_access_list_that_lets_another_account_in(
    home, src, index_path
):
    index_path.parent.mkdir(parents=True, mode=0o700)
    subprocess.run(
        [
            "/bin/chmod",
            "+a",
            "everyone allow list,search,file_inherit",
            str(index_path.parent),
        ],
        check=True,
    )
    assert access.is_open(index_path.parent)
    cli.main(["--db", str(index_path), "import", "--quiet"], src)
    assert not access.is_open(index_path.parent)


def test_only_search_says_a_phrase_and_only_to_a_terminal(home, src, index_path, capfd):
    run = ["--db", str(index_path)]
    for command in (["import"], ["status"], ["delete", *SECRET.split(), "--yes"]):
        cli.main([*run, *command], src)
    with pytest.raises(SystemExit):
        cli.main([*run, "search", "harbor"], src)
    out, err = capfd.readouterr()
    assert "deleted" in out
    for word in ("harbor", "maple", "passphrase", "pancakes"):
        assert word not in (out + err).lower()


def ask_as_talon(home, **asked):
    """The script as the Talon plugin runs it: macOS's Python, isolated, JSON both ways."""
    ran = subprocess.run(
        [sys.executable, "-I", str(SCRIPTS / "voice-history"), "talon"],
        input=json.dumps({"words": "", "when": "", "app": "", **asked}),
        env={**os.environ, "HOME": str(home)},
        capture_output=True,
        text=True,
        check=True,
    )
    assert ran.stderr == ""
    return json.loads(ran.stdout)


def test_a_computer_without_an_index_does_not_start_one(home):
    with pytest.raises(subprocess.CalledProcessError):
        ask_as_talon(home, do="search", words="maple", limit=5, offset=0)
    assert not (home / "data").exists()


# ------------------------------------------------------------------ the voice commands

user = actions.user


class AtOnce:
    """A thread that has finished by the time `start` returns."""

    def __init__(self, target, daemon):
        self.start = target


@pytest.fixture
def panel(home, index, monkeypatch, talon_cron, talon_clip):
    """Runs each command's work at once; call it for what the panel then says."""
    monkeypatch.setenv("HOME", str(home))
    # The script's own interpreter is macOS's, which a Linux runner also has, but this
    # one is certain to be there.
    run = voice_history.subprocess.run
    monkeypatch.setattr(
        voice_history.subprocess,
        "run",
        lambda argv, **how: run([sys.executable, *argv[1:]], **how),
    )
    monkeypatch.setattr(voice_history.threading, "Thread", AtOnce)
    monkeypatch.setattr(voice_history.cron, "after", after)
    yield lambda: [
        text for text, *_ in voice_history_panel.texts(voice_history_panel._view)
    ]
    voice_history_panel.hide()


def after(delay, callback):
    """The answer arrives at once; the panel's own 60 s timer never fires."""
    if delay == "0ms":
        callback()


def test_search_then_narrow_by_app_and_day(panel):
    user.voice_history_search("Maple harbor")
    assert "1–5 of 5 phrases" in panel()
    user.voice_history_app("chrome")
    assert "1–1 of 1 phrase" in panel()
    assert "Maple Harbor, again" in panel()
    assert "Fri, Dec 25, 2026 · 11:00 AM · Talon · Google Chrome" in panel()
    user.voice_history_day("12-23")
    assert panel()[:2] == [
        "“Maple harbor” · December 23 · in chrome",
        "No phrases found",
    ]


def test_a_day_without_a_search_open_shows_all_of_that_day(panel):
    user.voice_history_search("nothing like this")
    user.voice_history_close()
    user.voice_history_day("12-24")
    assert "harbor maple pancakes" in panel()


def test_more_pages_and_stops_at_the_last_one(panel, monkeypatch):
    monkeypatch.setattr(voice_history, "ROWS", 4)
    user.voice_history_search("maple")
    assert "1–4 of 6 phrases" in panel()
    user.voice_history_page(1)
    assert "5–6 of 6 phrases" in panel()
    user.voice_history_page(1)
    assert "5–6 of 6 phrases" in panel()


def test_copy_takes_the_numbered_phrase(panel):
    user.voice_history_search("maple")
    user.voice_history_copy(2)
    assert Clip.text() == "harbor maple pancakes"


def test_delete_waits_for_the_confirm_and_then_finds_nothing(panel, src):
    before = Path(src.talon_jsonl).read_text()
    user.voice_history_search(SECRET)
    user.voice_history_delete()
    assert panel()[0] == f"Delete “{SECRET}”?"
    assert panel()[panel().index("The search index") + 1] == "6 entries"
    assert Path(src.talon_jsonl).read_text() == before

    user.voice_history_delete_confirm()
    user.voice_history_search(SECRET)
    assert "No phrases found" in panel()
    assert SECRET not in Path(src.talon_jsonl).read_text().lower()


@pytest.mark.parametrize(
    "between",
    [
        lambda: user.voice_history_close(),
        lambda: user.voice_history_search("pancakes"),
    ],
    ids=["closed", "searched again"],
)
def test_confirm_does_nothing_once_the_count_is_off_the_screen(panel, src, between):
    before = Path(src.talon_jsonl).read_text()
    user.voice_history_search(SECRET)
    user.voice_history_delete()
    between()
    user.voice_history_delete_confirm()
    assert Path(src.talon_jsonl).read_text() == before


def test_deleting_removes_the_search_that_named_the_words(panel, src):
    """Asking for a private word by voice writes it to the history once more."""
    asked = spoken(
        "2026-12-31T08:00:00.000001",
        f"history search {SECRET}",
        path="user/trillium_talon/trillium/plugin/voice_history/voice_history.talon",
    )
    user.voice_history_search(SECRET)
    with open(src.talon_jsonl, "a") as log:
        log.write(json.dumps(asked) + "\n")
    user.voice_history_delete()
    user.voice_history_delete_confirm()
    assert SECRET not in Path(src.talon_jsonl).read_text().lower()


def test_nothing_said_reaches_the_log(panel, src, capfd):
    user.voice_history_search(SECRET)
    user.voice_history_copy(1)
    user.voice_history_delete()
    user.voice_history_delete_confirm()
    user.voice_history_day("no such day")
    out, err = capfd.readouterr()
    assert (out, err) == ("", "")
    assert "Nothing searched" in " ".join(panel())
