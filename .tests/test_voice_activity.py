"""Voice activity tail and session summary.

Intent, from the ask: count voice commands, dictation, sound interactions and button presses,
show the totals after a stream, and keep what was said private.
"""

import json
import sqlite3
import subprocess
import sys
import wave
from datetime import datetime, timedelta
from pathlib import Path

import talon

if hasattr(talon, "test_mode"):
    from types import SimpleNamespace

    import pytest

    from trillium.voice_activity import (
        handy,
        panel,
        recorder,
        summary,
        tail,
        voice_activity,
    )

    SCRIPT = Path(__file__).parent.parent / ".scripts" / "voice_stats.py"
    COMMON = {"ts", "mac", "kind", "origin"}
    # Handy 0.x's table after its migrations, as read from a live history.db.
    INSERT = """INSERT INTO transcription_history
        (file_name, timestamp, title, transcription_text, post_processed_text, source_name)
        VALUES (?,?,?,?,?,?)"""
    SCHEMA = """CREATE TABLE transcription_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT, file_name TEXT NOT NULL,
        timestamp INTEGER NOT NULL, saved BOOLEAN NOT NULL DEFAULT 0, title TEXT NOT NULL,
        transcription_text TEXT NOT NULL, post_processed_text TEXT, post_process_prompt TEXT,
        post_process_requested BOOLEAN NOT NULL DEFAULT 0, source_name TEXT, language TEXT,
        language_source TEXT)"""

    class Word(str):
        """A recognized word as Talon hands it to post:phrase: text with audio times."""

        def __new__(cls, text, start=None, end=None):
            word = super().__new__(cls, text)
            word.start, word.end = start, end
            return word

    def phrase(words, commands=1, timed=True):
        spoken = [
            Word(w, *((10.0 + i * 0.4, 10.3 + i * 0.4) if timed else (None, None)))
            for i, w in enumerate(words)
        ]
        return {"phrase": spoken, "parsed": [object()] * commands}

    def lines(directory):
        return [
            json.loads(line)
            for path in sorted(Path(directory).glob("events-*.jsonl"))
            for line in path.read_text().splitlines()
        ]

    def everything_on_disk(directory):
        return b"".join(
            p.read_bytes() for p in Path(directory).rglob("*") if p.is_file()
        )

    @pytest.fixture
    def mode(monkeypatch):
        current = {"mode": {"command"}}
        monkeypatch.setattr(
            recorder,
            "scope",
            SimpleNamespace(get=lambda name, default=None: current[name]),
        )
        return current

    def test_spoken_command_is_a_counts_only_line(voice_tail, mode):
        recorder.phrase(phrase(["zebra", "quartz", "marmalade"], commands=2))
        (line,) = lines(voice_tail)
        assert set(line) == COMMON | {"words", "commands", "ms", "mode"}
        assert (line["kind"], line["origin"], line["mode"]) == (
            "command",
            "mic",
            "command",
        )
        assert (line["words"], line["commands"], line["ms"]) == (3, 2, 1100)
        assert not any(
            w in everything_on_disk(voice_tail) for w in (b"zebra", b"quartz")
        )

    def test_mimicked_command_is_left_out_of_totals(voice_tail, mode):
        recorder.phrase(phrase(["save", "it"], timed=False))
        (line,) = lines(voice_tail)
        assert (line["origin"], line["ms"]) == ("mimic", 0)
        totals = summary.summarize(lines(voice_tail))
        assert (totals["words"], totals["command_phrases"], totals["left_out"]) == (
            0,
            0,
            1,
        )

    def test_command_that_changes_mode_counts_as_spoken(voice_tail, mode):
        recorder.before_phrase()
        mode["mode"] = {"sleep"}  # what "go to sleep" leaves behind by post:phrase
        recorder.phrase(phrase(["go", "to", "sleep"]))
        assert [line["kind"] for line in lines(voice_tail)] == ["command"]

    def test_dictation_mode_phrase_counts_as_dictation(voice_tail, mode):
        mode["mode"] = {"dictation"}
        recorder.phrase(phrase(["dear", "friend"]))
        (line,) = lines(voice_tail)
        assert (line["kind"], line["source"], line["words"]) == (
            "dictation",
            "talon",
            2,
        )

    def test_phone_utterance_is_tagged_phone(voice_tail, mode, monkeypatch):
        monkeypatch.setattr(recorder, "_phone_probe", lambda: True)
        recorder.phrase(phrase(["save", "it"]))
        assert [line["origin"] for line in lines(voice_tail)] == ["phone"]

    @pytest.fixture
    def binding(monkeypatch):
        ran = []
        monkeypatch.setattr(voice_activity, "actions", SimpleNamespace(next=ran.append))

        def press(trigger):
            voice_activity.KeyBindings.run_hotkey(SimpleNamespace(trigger=trigger))

        press.ran = ran
        return press

    def test_key_bindings_count_presses_not_releases_or_repeats(voice_tail, binding):
        for trigger in ["f19", "f19:up", "f1:repeat", "escape:passive"]:
            binding(trigger)
        assert [(line["key"], line["watched"]) for line in lines(voice_tail)] == [
            ("f19", False),
            ("escape", True),
        ]
        assert len(binding.ran) == 4  # every binding still ran

    def test_key_binding_runs_when_the_tail_cannot_be_written(binding, monkeypatch):
        def broken(*args, **kwargs):
            raise OSError("disk full")

        monkeypatch.setattr(tail, "append", broken)
        binding("f19")
        assert [hotkey.trigger for hotkey in binding.ran] == ["f19"]

    def test_tail_is_never_inside_talons_folder(tmp_path):
        inside = tmp_path / ".talon" / "recordings"
        assert tail.resolve_dir(str(inside), tmp_path / ".talon") == tail.DEFAULT_DIR
        outside = tmp_path / "voice"
        assert tail.resolve_dir(str(outside), tmp_path / ".talon") == outside

    @pytest.fixture
    def handy_dir(tmp_path):
        folder = tmp_path / "handy"
        (folder / "recordings").mkdir(parents=True)
        with sqlite3.connect(folder / "history.db") as db:
            db.execute(SCHEMA)
        return folder

    def add_take(folder, text, processed=None, source=None, seconds=2.5):
        with sqlite3.connect(folder / "history.db") as db:
            row = db.execute(
                INSERT,
                ("take.wav", 1798019351, "take", text, processed, source),
            ).lastrowid
        with wave.open(str(folder / "recordings" / "take.wav"), "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(16000)
            audio.writeframes(b"\0\0" * int(16000 * seconds))
        return row

    def takes(state, folder):
        got = []
        handy.poll(state, folder, write=lambda when, w, ms: got.append((w, ms)))
        return got

    def test_handy_counts_each_new_take_once_and_keeps_no_text(tmp_path, handy_dir):
        state = tmp_path / "state"
        add_take(handy_dir, "old history before counting began")
        assert takes(state, handy_dir) == []
        add_take(handy_dir, "um zebra quartz", processed="zebra quartz")
        add_take(handy_dir, "words from an imported file", source="talk.mp3")
        assert takes(state, handy_dir) == [(2, 2500)]
        assert takes(state, handy_dir) == []
        assert b"zebra" not in everything_on_disk(state)

    def test_handy_counts_a_failed_take_after_it_is_retried(tmp_path, handy_dir):
        state = tmp_path / "state"
        takes(state, handy_dir)
        failed = add_take(handy_dir, "")
        assert takes(state, handy_dir) == []
        with sqlite3.connect(handy_dir / "history.db") as db:
            db.execute(
                "UPDATE transcription_history SET transcription_text = ? WHERE id = ?",
                ("zebra quartz marmalade", failed),
            )
        assert takes(state, handy_dir) == [(3, 2500)]
        assert takes(state, handy_dir) == []

    def test_summary_adds_up_a_stream(voice_tail):
        def put(kind, origin, **counts):
            recorder.write(kind, origin, **counts)

        put("command", "mic", words=3, commands=2, ms=900)
        put("command", "mimic", words=9, commands=9, ms=0)
        put("dictation", "handy", source="handy", words=88, ms=41000)
        put("dictation", "mic", source="talon", words=4, ms=1000)
        put("duet", "duet", words=50, messages=3)
        put("sound", "mic", sound="tongue-click", did="repeat")
        put("sound", "mic", sound="tongue-click", did="repeat")
        put("sound", "mic", sound="clap", did="none")
        put("button", "key", key="f19", watched=False)
        put("button", "key", key="escape", watched=True)
        s = summary.summarize(lines(voice_tail))
        assert s["words"] == 3 + 88 + 4 + 50
        assert (s["command_phrases"], s["commands_run"], s["left_out"]) == (1, 2, 1)
        assert (s["handy_takes"], s["talon_dictations"]) == (1, 1)
        assert s["acted"] == [("tongue-click", "repeat", 2)]
        assert (s["sounds_acted"], s["sounds_heard"]) == (2, 1)
        assert (s["buttons"], s["buttons_watched"]) == (1, 1)
        assert (s["talk_ms"], s["dictation_ms"]) == (42900, 42000)

    def test_stream_commands_start_and_end_a_session_with_its_summary(
        voice_tail, monkeypatch
    ):
        views, calls = [], []
        monkeypatch.setattr(panel, "show", views.append)
        monkeypatch.setattr(voice_activity, "poll_handy", lambda: None)
        monkeypatch.setattr(
            voice_activity,
            "actions",
            SimpleNamespace(next=lambda *args: calls.append(args)),
        )
        earlier = datetime.now() - timedelta(minutes=1)
        recorder.write("command", "mic", earlier, words=7, commands=1, ms=500)
        voice_activity.StreamSessions.obs_start_stream()
        recorder.write("command", "mic", words=2, commands=1, ms=500)
        voice_activity.StreamSessions.obs_stop_stream()
        recorder.write("command", "mic", words=11, commands=1, ms=500)  # after it
        assert len(calls) == 2  # OBS was still told to start and stop
        (view,) = views
        assert (view["title"], view["summary"]["words"]) == ("Stream stats", 2)

    def test_stopping_a_stream_leaves_an_off_stream_session_running(
        voice_tail, monkeypatch
    ):
        views = []
        monkeypatch.setattr(panel, "show", views.append)
        monkeypatch.setattr(
            voice_activity, "actions", SimpleNamespace(next=lambda: None)
        )
        voice_activity.start_session()
        voice_activity.StreamSessions.obs_stop_stream()
        assert views == []
        assert summary.last_session(voice_tail)[3]  # still running

    def test_panel_shows_the_headline_numbers(voice_tail):
        recorder.write("command", "mic", words=273, commands=151, ms=106000)
        recorder.write("dictation", "handy", source="handy", words=729, ms=364000)
        view = voice_activity.today_view()
        written = [text for text, *_ in panel.texts(view)]
        assert "1,002" in written
        assert "273 in commands · 729 dictated · Duet not reported" in written
        assert "151 commands run" in written
        assert "7.8 min" in written

    def run_script(directory, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--dir", str(directory), *args],
            capture_output=True,
            text=True,
        )

    def test_duet_counts_come_in_through_the_script(tmp_path):
        since = datetime.now().replace(microsecond=0).isoformat()
        added = run_script(tmp_path, "add", "duet", "--words", "120", "--messages", "4")
        assert added.returncode == 0, added.stderr
        totals = json.loads(run_script(tmp_path, "summary", "--since", since).stdout)
        assert (totals["duet_reported"], totals["duet_words"], totals["words"]) == (
            True,
            120,
            120,
        )
        refused = run_script(
            tmp_path, "add", "duet", "--words", "-1", "--messages", "1"
        )
        assert refused.returncode != 0

    @pytest.fixture
    def sound_env(talon_actions, talon_settings, mode):
        from trillium._boolean_print import boolean_print  # noqa: F401
        from trillium.plugin.parrot import parrot
        from trillium.plugin.repeater import repeater

        return parrot, repeater

    def test_sounds_record_what_they_did(voice_tail, sound_env, monkeypatch):
        parrot, repeater = sound_env
        parrot.UserActions.noise_clap()
        parrot.UserActions.noise_suppress_clicks()  # that one fires on talking
        monkeypatch.setattr(repeater, "repeat_last_repeatable", lambda *args: True)
        repeater.UserActions.noise_tongue_click()
        monkeypatch.setattr(repeater, "opposite", lambda *args: False)
        repeater.UserActions.noise_cmere()
        assert [(line["sound"], line["did"]) for line in lines(voice_tail)] == [
            ("clap", "none"),
            ("tongue-click", "repeat"),
            ("kitty-cmere", "none"),
        ]
