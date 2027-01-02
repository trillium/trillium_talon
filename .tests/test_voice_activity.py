"""Voice activity tail and session summary.

Intent, from the ask: count voice commands, dictation, sound interactions and button presses,
show the totals after a stream, and keep what was said private.
"""

import importlib
import json
import sqlite3
import subprocess
import sys
import wave
from datetime import datetime, timedelta
from pathlib import Path

import talon

if hasattr(talon, "test_mode"):
    from types import ModuleType, SimpleNamespace

    import pytest
    from talon.scripting import global_executor

    from trillium.core.on_phrase import then_mimic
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
    def binding():
        """A press as Talon dispatches it: straight to the executor, past every action."""
        global_executor.ran.clear()

        def press(trigger):
            global_executor.run_hotkey(SimpleNamespace(trigger=trigger))

        press.ran = global_executor.ran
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

    def test_reloading_the_module_counts_a_press_once(voice_tail, binding):
        voice_activity.count_bindings(global_executor)
        binding("f19")
        assert len(lines(voice_tail)) == 1
        assert len(binding.ran) == 1

    def test_binding_runs_when_talon_passes_an_argument_it_does_not_today(voice_tail):
        """The approved plan: one fault must not stop every key binding."""

        class LaterExecutor:
            def run_hotkey(self, hotkey, extra):
                return (hotkey.trigger, extra)

        executor = LaterExecutor()
        voice_activity.count_bindings(executor)
        press = SimpleNamespace(trigger="f19")
        assert executor.run_hotkey(press, "new") == ("f19", "new")
        assert [line["key"] for line in lines(voice_tail)] == ["f19"]

    def test_binding_runs_when_its_trigger_cannot_be_read(voice_tail):
        """The approved plan: one fault must not stop every key binding."""
        global_executor.ran.clear()
        unreadable = SimpleNamespace()
        global_executor.run_hotkey(unreadable)
        assert global_executor.ran == [unreadable]
        assert lines(voice_tail) == []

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

    def test_panel_keeps_the_heard_count_on_its_own_line(voice_tail):
        for did, count in (("repeat", 36), ("reverse", 5), ("none", 254)):
            for _ in range(count):
                recorder.write("sound", "mic", sound="tongue-click", did=did)
        written = [text for text, *_ in panel.texts(voice_activity.today_view())]
        assert "36 tongue-click repeats · 5 tongue-click reverses" in written
        assert "254 heard only" in written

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

    def test_sounds_record_what_they_did(
        counted_sounds, sound_env, talon_actions, monkeypatch
    ):
        parrot, repeater = sound_env
        talon_actions.register_test_action("core", "repeat_phrase", lambda n: None)
        talon_actions.register_test_action(
            "core",
            "last_command",
            lambda: (SimpleNamespace(trigger="some command"), None),
        )
        talon_actions.user.clear_repeat_overrides()
        monkeypatch.setattr(repeater, "last_repeatable_cmd", None)
        parrot.UserActions.noise_clap()
        parrot.UserActions.noise_suppress_clicks()  # that one fires on talking
        for name in ("lip_pop", "tongue_click", "cmere", "hiss", "shh", "piggy_oink"):
            getattr(parrot.UserActions, f"noise_{name}")()
        repeater.UserActions.noise_tongue_click()  # repeats the last command
        repeater.UserActions.noise_cmere()  # nothing to reverse
        repeater.UserActions.noise_lip_pop()
        assert counted_sounds() == [
            ("clap", "none"),
            ("lip-pop", "none"),
            ("tongue-click", "none"),
            ("kitty-cmere", "none"),
            ("hiss", "none"),
            ("shh", "none"),
            ("piggy-oink", "none"),
            ("tongue-click", "repeat"),
            ("kitty-cmere", "none"),
            ("lip-pop", "none"),
        ]

    def test_talking_prints_nothing(counted_sounds, sound_env, capsys):
        parrot, _ = sound_env
        parrot.UserActions.noise_suppress_clicks()
        assert capsys.readouterr().out == ""
        parrot.UserActions.noise_hiss()
        assert counted_sounds() == [("hiss", "none")]

    def test_saying_reverse_is_not_counted_as_a_sound(
        counted_sounds, sound_env, talon_actions
    ):
        _, repeater = sound_env
        reversed_ = []

        def cmere():
            reversed_.append(True)
            recorder.sound("kitty-cmere", "reverse")

        talon_actions.register_test_action("user", "noise_cmere", cmere)
        talon_actions.user.repeater_reverse_spoken()
        assert (reversed_, counted_sounds()) == ([True], [])
        cmere()  # the mouth sound itself still counts
        assert counted_sounds() == [("kitty-cmere", "reverse")]

    @pytest.fixture
    def repo_root(monkeypatch):
        """Imports a module of core/ or plugin/ the way Talon does, inside one package,
        with its recorder being the one under test."""
        root = ModuleType("talonroot")
        root.__path__ = [str(Path(__file__).parent.parent)]
        monkeypatch.setitem(sys.modules, "talonroot", root)
        for name in ("", ".voice_activity", ".voice_activity.recorder"):
            monkeypatch.setitem(
                sys.modules,
                f"talonroot.trillium{name}",
                importlib.import_module(f"trillium{name}"),
            )
        before = set(sys.modules)
        yield lambda name: importlib.import_module(f"talonroot.{name}")
        for name in set(sys.modules) - before:
            if name.startswith("talonroot"):
                del sys.modules[name]

    def test_pop_and_hiss_handlers_record_what_they_did(
        repo_root, counted_sounds, talon_actions, talon_settings, monkeypatch
    ):
        noise = repo_root("core.noise")
        wake = repo_root("core.modes.sleep_mode_pop_twice_to_wake")
        repeat = repo_root("trillium.plugin.repeater.pop_twice_to_repeat")
        mouse = repo_root("plugin.mouse.mouse")
        # Its GUI needs egui, which only Talon ships.
        monkeypatch.setitem(
            sys.modules,
            "talonroot.core.gui.gui",
            SimpleNamespace(open_gui=lambda **_: lambda draw: draw),
        )
        scroll = repo_root("plugin.mouse.mouse_scroll")
        talon_actions.register_test_action("", "skip", lambda: None)
        talon_actions.register_test_action("", "mouse_click", lambda: None)
        talon_actions.register_test_action("core", "repeat_command", lambda: None)
        talon_actions.register_test_action("speech", "enable", lambda: None)
        for name in ("mouse_drag_end", "mouse_scroll_stop"):
            talon_actions.register_test_action("user", name, lambda: False)
        talon_actions.register_test_action(
            "user", "mouse_scroll_down_continuous", lambda: None
        )
        for name in ("control_zoom_enabled", "control_enabled", "control1_enabled"):
            talon_actions.register_test_action("tracking", name, lambda: False)
        talon_settings.set("user.double_pop_speed_minimum", 0.1)
        talon_settings.set("user.double_pop_speed_maximum", 0.3)
        talon_settings.set("user.mouse_enable_pop_click", 2)
        talon_settings.set("user.mouse_enable_hiss_scroll", True)
        noise.Actions.noise_trigger_pop()
        mouse.UserActions.noise_trigger_pop()
        talon_settings.set("user.mouse_enable_pop_click", 0)
        mouse.UserActions.noise_trigger_pop()
        scroll.UserActions.noise_trigger_hiss(True)
        for module in (wake, repeat):
            clock = iter([100.0, 100.0, 100.2, 100.2])
            monkeypatch.setattr(
                module, "time", SimpleNamespace(perf_counter=clock.__next__)
            )
            module.time_last_pop = 0.0
            module.UserActions.noise_trigger_pop()
            module.UserActions.noise_trigger_pop()
        assert counted_sounds() == [
            ("pop", "none"),
            ("pop", "click"),
            ("pop", "none"),
            ("hiss", "scroll"),
            ("pop", "none"),
            ("pop", "wake"),
            ("pop", "none"),
            ("pop", "repeat"),
        ]

    def test_then_chain_counts_once_as_it_was_spoken(
        voice_tail, mode, talon_actions, monkeypatch
    ):
        monkeypatch.setattr(
            then_mimic,
            "scope",
            SimpleNamespace(get=lambda name, default=None: mode.get(name, default)),
        )

        def replay(text):
            # Talon runs a mimicked phrase's hooks before mimic returns.
            recorder.before_phrase()
            recorder.phrase(phrase(text.split(), timed=False))

        talon_actions.register_test_action("", "mimic", replay)
        monkeypatch.setattr(then_mimic.cron, "after", lambda _, run: run())
        spoken = phrase(["save", "then", "close"])
        del spoken["parsed"]
        spoken["parsed"] = SimpleNamespace(_sequence=[object()])
        recorder.before_phrase()
        then_mimic.on_pre_phrase(spoken)
        then_mimic.on_post_phrase(spoken)
        (line,) = lines(voice_tail)
        assert (line["origin"], line["words"], line["commands"], line["ms"]) == (
            "mic",
            3,
            2,
            1100,
        )

    def test_command_spoken_asleep_counts(voice_tail, mode):
        mode["mode"] = {"sleep"}
        recorder.before_phrase()
        mode["mode"] = {"command"}  # "wake up" has woken it by post:phrase
        recorder.phrase(phrase(["wake", "up"]))
        (line,) = lines(voice_tail)
        assert (line["kind"], line["mode"], line["words"]) == ("command", "sleep", 2)

    def test_new_stream_replaces_one_left_open_and_spares_your_own_session(
        voice_tail, monkeypatch
    ):
        views = []
        monkeypatch.setattr(panel, "show", views.append)
        monkeypatch.setattr(voice_activity, "poll_handy", lambda: None)
        monkeypatch.setattr(
            voice_activity, "actions", SimpleNamespace(next=lambda: None)
        )
        hour_ago = datetime.now() - timedelta(hours=1)
        # A stream ended in OBS itself, so its session was never stopped.
        recorder.write("session", "talon", hour_ago, session="start", stream=True)
        recorder.write("command", "mic", hour_ago, words=7, commands=1, ms=500)
        voice_activity.start_session()
        voice_activity.StreamSessions.obs_start_stream()
        recorder.write("command", "mic", words=2, commands=1, ms=500)
        voice_activity.StreamSessions.obs_stop_stream()
        (view,) = views
        assert (view["title"], view["summary"]["words"]) == ("Stream stats", 2)
        assert summary.last_session(voice_tail, stream=False)[3]  # still running

    def test_voice_stats_stop_ends_your_own_session_not_a_later_stream(
        voice_tail, monkeypatch
    ):
        views = []
        monkeypatch.setattr(panel, "show", views.append)
        monkeypatch.setattr(voice_activity, "poll_handy", lambda: None)
        earlier = datetime.now() - timedelta(minutes=1)
        recorder.write("session", "talon", earlier, session="start", stream=False)
        voice_activity.start_session(stream=True)
        voice_activity.Actions.voice_stats_stop()
        assert [view["title"] for view in views] == ["Voice stats"]
        assert summary.last_session(voice_tail, stream=True)[3]  # still running

    def test_show_takes_the_newest_session_over_a_stream_left_open(
        voice_tail, monkeypatch
    ):
        monkeypatch.setattr(voice_activity, "poll_handy", lambda: None)
        monkeypatch.setattr(panel, "show", lambda view: None)
        hour_ago = datetime.now() - timedelta(hours=1)
        # A stream ended in OBS itself, so its session was never stopped.
        recorder.write("session", "talon", hour_ago, session="start", stream=True)
        voice_activity.start_session()
        voice_activity.Actions.voice_stats_stop()
        assert voice_activity.session_view()["title"] == "Voice stats"

    def test_handy_take_whose_write_failed_is_counted_next_time(
        voice_tail, handy_dir, monkeypatch
    ):
        monkeypatch.setattr(handy, "HANDY_DIR", handy_dir)
        real_poll, real_append = handy.poll, tail.append
        monkeypatch.setattr(
            handy, "poll", lambda state, write: real_poll(state, handy_dir, write)
        )
        voice_activity.poll_handy()  # first run only notes the newest take
        add_take(handy_dir, "zebra quartz")

        def full(*args):
            raise OSError("disk full")

        monkeypatch.setattr(tail, "append", full)
        voice_activity.poll_handy()
        monkeypatch.setattr(tail, "append", real_append)
        voice_activity.poll_handy()
        assert [line["words"] for line in lines(voice_tail)] == [2]
