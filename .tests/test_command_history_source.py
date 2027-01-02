"""Where each line of the command history says its phrase came from.

Intent, from the ask: a phrase run with Talon's `mimic` is written as `mimic` and one from
the phone receiver as `phone`, so neither counts as something said to this Mac. What was
spoken stays `voice`, and lines already written stay as they are.
"""

import json
from types import SimpleNamespace

import talon

if hasattr(talon, "test_mode"):
    import pytest

    from trillium.core.on_phrase import on_phrase, then_mimic
    from trillium.core.on_phrase.command_logger import command_logger
    from trillium.core.phrase_replacer import phrase_replacer
    from trillium.plugin.dictation_coach import analyze_corrections
    from trillium.voice_activity import recorder

    # A simulated phrase as version 2.1 wrote it.
    OLD_LINE = (
        '{"version": "2.1", "action_type": "command", "source": "voice", '
        + '"timestamp": "2027-01-01T10:22:14.120394", "phrase": "page down", "words": '
        + '[{"text": "page", "start": null, "end": null}, '
        + '{"text": "down", "start": null, "end": null}], "commands": []}\n'
    )

    class Word(str):
        """A recognized word as Talon hands it to a phrase hook: text with audio times."""

        def __new__(cls, text, start, end):
            word = super().__new__(cls, text)
            word.start, word.end = start, end
            return word

    class Parsed(list):
        """Talon's `parsed`: one capture for each command, emptied through `_sequence`."""

        @property
        def _sequence(self):
            return list(self)

        @_sequence.setter
        def _sequence(self, captures):
            self[:] = captures

    class Capture(list):
        _name = "page___lbuser_2earrow_rb_"

        def __init__(self, words):
            super().__init__()
            self._unmapped, self._capture = words, []

    @pytest.fixture
    def talon_runs(talon_actions, talon_recordings, monkeypatch):
        """Hands a phrase to the repo's hooks in Talon's order, pre then post."""
        modes = {"mode": {"command"}, "tag": set()}
        scope = SimpleNamespace(get=lambda name, default=None: modes.get(name, default))
        for module in (command_logger, recorder, then_mimic):
            monkeypatch.setattr(module, "scope", scope)
        monkeypatch.setattr(recorder, "_phone_probe", None)
        monkeypatch.setattr(recorder, "_spoken", None)
        monkeypatch.setattr(then_mimic, "_pending_mimics", [])
        (talon_recordings / "commands").mkdir(parents=True)
        command = SimpleNamespace(
            rule=SimpleNamespace(rule="page down"),
            script=SimpleNamespace(
                code="key(pagedown)", filename="/talon/user/keys.talon", start_line=3
            ),
        )
        ran = []

        def run(words):
            capture = Capture([str(w) for w in words])
            ran[:] = [[(command, capture)]]
            spoken = {"phrase": words, "parsed": Parsed([capture])}
            phrase_replacer.pre_phrase(spoken)
            on_phrase.on_pre_phrase(spoken)
            on_phrase.on_post_phrase(spoken)

        talon_actions.register_test_action("settings", "get", lambda name: True)
        talon_actions.register_test_action("speech", "enabled", lambda: True)
        talon_actions.register_test_action("core", "recent_commands", lambda: ran)
        # Talon runs a mimicked phrase's hooks, on plain words, before mimic returns.
        talon_actions.register_test_action(
            "", "mimic", lambda text: run(text.split(" "))
        )
        return run

    def speak(run, text):
        run(
            [
                Word(w, 10.0 + i * 0.4, 10.3 + i * 0.4)
                for i, w in enumerate(text.split())
            ]
        )

    def simulate(_run, text):
        talon.actions.mimic(text)

    @pytest.fixture
    def speak_on_phone(monkeypatch):
        def send(run, text):
            # The receiver waits for the phrase only until its own call returns.
            with monkeypatch.context() as waiting:
                waiting.setattr(recorder, "_phone_probe", lambda: True)
                speak(run, text)

        return send

    @pytest.fixture
    def give(request, speak_on_phone):
        return speak_on_phone if request.param == "phone" else request.param

    def history(folder):
        lines = (folder / "command_history.jsonl").read_text().splitlines()
        return [(e["phrase"], e["source"]) for e in map(json.loads, lines)]

    def files(folder):
        entries = [
            json.loads(p.read_text()) for p in (folder / "commands").glob("*.json")
        ]
        return [(e["phrase"], e["source"]) for e in entries]

    GIVEN = pytest.mark.parametrize(
        "give, source",
        [(speak, "voice"), (simulate, "mimic"), ("phone", "phone")],
        ids=["spoken", "simulated", "from the phone"],
        indirect=["give"],
    )

    @GIVEN
    def test_a_phrase_is_written_with_where_it_came_from(
        talon_runs, talon_recordings, give, source
    ):
        give(talon_runs, "page down")
        assert history(talon_recordings) == [("page down", source)]
        assert files(talon_recordings) == [("page down", source)]

    @GIVEN
    def test_each_part_of_a_then_chain_has_the_source_of_the_chain(
        talon_runs, talon_recordings, talon_cron, give, source
    ):
        """Talon replays the parts with mimic, yet a spoken chain was spoken."""
        give(talon_runs, "page down then page up then page last")
        talon_cron.trigger()
        assert history(talon_recordings) == [
            ("page down", source),
            ("page up", source),
            ("page last", source),
        ]

    @GIVEN
    def test_a_corrected_word_does_not_change_the_source(
        talon_runs, talon_recordings, tmp_path, monkeypatch, give, source
    ):
        """A spoken phrase must not read as simulated because its words were corrected."""
        rows = tmp_path / "phrase_replacements.csv"
        rows.write_text("Type,Replacement,Original\ncommand,page down,cage down\n")
        monkeypatch.setattr(phrase_replacer, "REPLACEMENTS_FILE", rows)
        monkeypatch.setattr(phrase_replacer, "_phrase_index", {})
        monkeypatch.setattr(phrase_replacer, "_find_module", lambda suffix: None)
        phrase_replacer._load_replacements()
        give(talon_runs, "cage down")
        assert history(talon_recordings) == [("page down", source)]

    def test_lines_already_written_stay_as_they_are(talon_runs, talon_recordings):
        path = talon_recordings / "command_history.jsonl"
        path.write_text(OLD_LINE)
        simulate(talon_runs, "page down")
        assert path.read_text().startswith(OLD_LINE)
        assert history(talon_recordings) == [
            ("page down", "voice"),
            ("page down", "mimic"),
        ]

    @pytest.mark.parametrize("source, found", [("voice", 1), ("mimic", 0)])
    def test_only_spoken_corrections_suggest_a_misheard_word(
        tmp_path, monkeypatch, source, found
    ):
        """The dictation coach learns from what was said, not from a test that types."""

        def entry(second, rule, phrase):
            return {
                "version": "2.2",
                "source": source,
                "timestamp": f"2027-01-01T10:22:{second:02}.120394",
                "phrase": phrase,
                "commands": [{"rule": rule, "phrase": phrase}],
                "context": {"window": {"id": 7, "title": "Notes"}},
            }

        path = tmp_path / "command_history.jsonl"
        path.write_text(
            "".join(
                json.dumps(e) + "\n"
                for e in [
                    entry(1, "<user.raw_prose>", "jason file"),
                    entry(3, "destroy", "destroy"),
                    entry(5, "<user.raw_prose>", "json file"),
                ]
            )
        )
        monkeypatch.setattr(analyze_corrections, "COMMANDS_JSONL", path)
        records = analyze_corrections.load_all_commands()
        assert len(analyze_corrections.find_correction_sequences(records)) == found
