"""Spoken words stay out of talon.log.

Source: a privacy fix. Under Talon, print goes to talon.log. The dictation, clear, go,
window naming, friction and ticket actions printed the words they were given, so what
was dictated, such as a private message, was kept in a plain text log.

The public talon_recall package is copied from several of these files, and its own tests
make the same demand.
"""

import talon

if hasattr(talon, "test_mode"):
    import sys
    import types

    import pytest

    SPOKEN = "transfer four hundred dollars to Dana"
    PRIVATE_WORDS = ("transfer", "hundred", "dollars", "dana")

    @pytest.fixture
    def log(capfd, caplog):
        """Call it for everything printed or logged so far, in lower case."""
        caplog.set_level(0)

        def read():
            captured = capfd.readouterr()
            return (captured.out + captured.err + caplog.text).lower()

        return read

    def _assert_no_spoken_words(log_text):
        assert [word for word in PRIVATE_WORDS if word in log_text] == []

    @pytest.fixture
    def typed(talon_actions):
        texts = []
        talon_actions.register_test_action("", "insert", texts.append)
        return texts

    @pytest.fixture
    def keys(talon_actions):
        pressed = []
        talon_actions.register_test_action("", "key", pressed.append)
        for side in ("left", "right"):
            talon_actions.register_test_action(
                "edit", side, lambda side=side: pressed.append(side)
            )
        return pressed

    # ── Dictation ──

    @pytest.fixture
    def dictate(load_plugin, talon_actions, typed):
        talon_actions.register_test_action(
            "user", "add_phrase_to_history", lambda text: None
        )
        return load_plugin("core.formatters.formatters").Actions

    def test_dictating_formatted_text(dictate, typed, log):
        dictate.insert_formatted(SPOKEN, "CAPITALIZE_FIRST_WORD")

        assert typed == ["Transfer four hundred dollars to Dana"]
        _assert_no_spoken_words(log())

    def test_dictating_several_strings(dictate, typed, log):
        dictate.insert_many(["transfer four hundred ", "dollars to Dana"])

        assert typed == ["transfer four hundred ", "dollars to Dana"]
        _assert_no_spoken_words(log())

    # ── Clear and go ──

    @pytest.fixture
    def clear(load_plugin, talon_actions, monkeypatch):
        talon_actions.register_test_action(
            "user", "show_follow_on_hints", lambda *args: None
        )
        # Only the history list is read; the real module draws a window on import.
        history = types.ModuleType("phrase_history")
        history.phrase_history = []
        text = types.ModuleType("text")
        text.phrase_history = history
        plugin = load_plugin("trillium.clear_text_commands")
        monkeypatch.setitem(sys.modules, "repo_under_test.core.text", text)
        plugin.history = history
        return plugin

    @pytest.mark.parametrize(
        "history, backspaces",
        [([], 7), (["see you tomorrow"], 7), ([SPOKEN], 15)],
        ids=["no history", "not in history", "in history"],
    )
    def test_clearing_back_to_a_word(clear, keys, log, history, backspaces):
        clear.history.phrase_history = list(history)

        clear.Actions.clear_back_to_word("dollars")

        assert keys == ["backspace"] * backspaces
        _assert_no_spoken_words(log())

    @pytest.mark.parametrize(
        "action, key",
        [
            ("clear_left_by_text", "backspace"),
            ("clear_right_by_text", "delete"),
            ("go_left_by_text", "left"),
            ("go_right_by_text", "right"),
        ],
    )
    def test_clearing_and_moving_by_spoken_text(clear, keys, log, action, key):
        getattr(clear.Actions, action)("dollars")

        assert keys == [key] * 7
        _assert_no_spoken_words(log())

    # ── Window names ──

    @pytest.fixture
    def naming(load_plugin, talon_actions, monkeypatch, tmp_path):
        """The naming actions over one saved window called "alpha"."""
        state = load_plugin("plugin.recall.recall_state")
        # The default path is the checkout's own saved_windows.json.
        monkeypatch.setattr(state, "STORAGE_FILE", tmp_path / "saved_windows.json")
        plugin = load_plugin("plugin.recall.recall_alias")
        for name in ("flash", "show_prompt", "hide_prompt"):
            monkeypatch.setattr(plugin.recall_overlay, name, lambda *args: None)
        talon_actions.register_test_action(
            "user", "create_spoken_forms_from_map", lambda names, **options: names
        )
        for name in ("add_recall_alias", "recall_combine", "recall_pending_finish"):
            talon_actions.register_test_action(
                "user", name, getattr(plugin.Actions, name)
            )
        state.saved_windows.clear()
        state.saved_windows["alpha"] = {"id": 1, "aliases": []}
        plugin.windows = state.saved_windows
        return plugin

    def test_answering_the_alias_prompt(naming, log):
        naming.Actions.recall_alias_start("alpha")
        naming.Actions.recall_pending_finish(["transfer", "dollars"])

        assert naming.windows["alpha"]["aliases"] == ["transfer dollars"]
        _assert_no_spoken_words(log())

    def test_answering_the_alias_prompt_with_the_alias_command(naming, log):
        naming.Actions.recall_alias_start("alpha")
        naming.Actions.recall_alias_start("dollars")

        assert naming.windows["alpha"]["aliases"] == ["dollars"]
        _assert_no_spoken_words(log())

    def test_answering_the_combine_prompt(naming, log):
        naming.windows["dollars"] = {"id": 2, "aliases": []}

        naming.Actions.recall_combine_start("alpha")
        naming.Actions.recall_pending_finish("dollars")

        assert naming.windows == {"alpha": {"id": 1, "aliases": ["dollars"]}}
        _assert_no_spoken_words(log())

    def test_promoting_an_alias(naming, log):
        naming.windows["alpha"]["aliases"] = ["dollars"]

        naming.Actions.recall_promote("dollars")

        assert naming.windows == {"dollars": {"id": 1, "aliases": ["alpha"]}}
        _assert_no_spoken_words(log())

    def test_promoting_words_that_are_no_alias(naming, log):
        naming.Actions.recall_promote("transfer dollars")

        assert list(naming.windows) == ["alpha"]
        _assert_no_spoken_words(log())

    # ── Commands that take free speech ──

    def test_words_after_a_window_name_that_are_no_command(
        load_plugin, talon_actions, monkeypatch, log
    ):
        plugin = load_plugin("plugin.recall.recall_revive")
        armed = []
        monkeypatch.setattr(plugin, "arm_click_dictation", lambda: armed.append(True))
        talon_actions.register_test_action("user", "recall_window", lambda name: None)

        def mimic(text):
            # Talon's own error for a phrase it cannot parse, as talon.log showed it.
            raise RuntimeError(f"failed to parse phrase: {text.split()}")

        talon_actions.register_test_action("", "mimic", mimic)

        plugin.Actions.recall_window_and_mimic("alpha", SPOKEN)

        assert armed == [True]
        text = log()
        assert "mimic failed" in text
        _assert_no_spoken_words(text)

    def test_a_then_chain_with_a_part_that_is_no_command(
        load_plugin, talon_actions, talon_cron, log
    ):
        then_mimic = load_plugin("trillium.core.on_phrase.then_mimic")
        ran = []

        def mimic(text):
            if text == SPOKEN:
                raise RuntimeError(f"failed to parse phrase: {text.split()}")
            ran.append(text)

        talon_actions.register_test_action("", "mimic", mimic)
        then_mimic._pending_mimics = [["save"], SPOKEN.split(), ["close"]]

        then_mimic.on_post_phrase({})
        talon_cron.trigger()

        assert ran == ["save"]
        text = log()
        assert "[then] stopped at part 2 of 3: runtimeerror" in text
        _assert_no_spoken_words(text)

    @pytest.mark.parametrize(
        "simulated",
        [
            lambda speech: speech.simulate_failure(f"Failed to parse: {SPOKEN}"),
            lambda speech: speech.simulate(f'[1] "{SPOKEN}"'),
        ],
        ids=["Talon cannot parse it", "no command in the answer"],
    )
    def test_a_spoken_phrase_that_cannot_be_analyzed(
        load_plugin, talon_actions, monkeypatch, log, simulated
    ):
        on_phrase = load_plugin("trillium.core.on_phrase.on_phrase")
        talon_actions.register_test_action("settings", "get", lambda name: True)
        talon_actions.register_test_action("core", "recent_commands", list)
        talon_actions.register_test_action("speech", "enabled", lambda: True)
        monkeypatch.setattr(on_phrase.voice_activity, "phrase", lambda phrase: None)
        simulated(talon.speech_system)

        on_phrase.on_post_phrase({"phrase": SPOKEN.split(), "parsed": [object()]})
        talon.speech_system.reset()

        text = log()
        assert "analyze/log error" in text
        _assert_no_spoken_words(text)

    def test_reporting_friction(
        load_plugin, talon_actions, talon_cron, monkeypatch, tmp_path, log
    ):
        plugin = load_plugin("trillium.friction.friction")
        saved = tmp_path / "friction.jsonl"
        monkeypatch.setattr(plugin.ops, "FRICTION_LOG", saved)
        monkeypatch.setattr(
            plugin.state, "FRICTION_STATE_FILE", tmp_path / "friction_state.json"
        )
        monkeypatch.setattr(plugin.friction_overlay, "show", lambda *args: None)
        talon_actions.register_test_action("user", "mode_indicator_set_color", str)

        plugin.Actions.friction_capture("dollars")
        plugin.Actions.friction_append(SPOKEN)

        assert f'"title": "{SPOKEN}"' in saved.read_text()
        _assert_no_spoken_words(log())

    def test_starting_a_ticket(load_plugin, talon_actions, talon_cron, log):
        plugin = load_plugin("trillium.ticket.ticket")
        talon_actions.register_test_action("user", "mode_indicator_set_color", str)

        plugin.Actions.ticket_capture("dollars")

        assert plugin.state.raw_scope == "dollars"
        _assert_no_spoken_words(log())

    def test_saving_loading_and_deleting_a_display_profile(
        load_plugin, talon_actions, monkeypatch, tmp_path, log
    ):
        plugin = load_plugin("trillium.displayplacer")
        monkeypatch.setattr(plugin, "PROFILES_DIR", tmp_path)
        arrangement = 'displayplacer "id:1 res:1920x1080"'
        monkeypatch.setattr(plugin, "_get_current_command", lambda: arrangement)
        applied = []
        monkeypatch.setattr(
            plugin.subprocess, "Popen", lambda cmd, **options: applied.append(cmd)
        )
        talon_actions.register_test_action("user", "notify", lambda *a, **options: None)

        plugin.Actions.display_save_profile("transfer dollars")
        plugin.Actions.display_load_profile("transfer dollars")
        plugin.Actions.display_delete_profile("transfer dollars")
        plugin.Actions.display_load_profile("transfer dollars")

        assert applied == [arrangement]
        assert list(tmp_path.glob("*.json")) == []
        _assert_no_spoken_words(log())

    def test_giving_happy_a_command(load_plugin, talon_cron, monkeypatch, log):
        plugin = load_plugin("trillium.happy_run.happy_run")
        window = object()
        started = []
        monkeypatch.setattr(plugin, "get_current_directory", lambda: "/work")
        monkeypatch.setattr(
            plugin, "create_terminal_window", lambda folder: ("iTerm2", window)
        )
        monkeypatch.setattr(plugin, "run_async", lambda *args: started.append(args))

        plugin.Actions.happy_run(SPOKEN)

        assert started == [("iTerm2", window, SPOKEN)]
        _assert_no_spoken_words(log())

    def test_a_phrase_named_for_aborting_but_said_later(load_plugin, log):
        class Word(str):
            start, end = 20.0, 21.5

        abort = load_plugin("trillium.core.on_phrase.abort.abort")
        abort.Actions.abort_specific_phrases([SPOKEN], 3.0, 4.5)

        aborted, _ = abort.abort_update_phrase(
            {"phrase": [Word(word) for word in SPOKEN.split()]}
        )

        assert aborted is False
        text = log()
        assert "3.0-4.5" in text
        assert "20.0-21.5" in text
        _assert_no_spoken_words(text)
