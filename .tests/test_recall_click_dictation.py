"""Saying a recall / herdr name arms the next tongue click for click-to-dictate.

Flow under test: recall focus arms `user.pondering_enable` as the repeat
override, the repeater's post-phrase hook must NOT clear it (the recall rule
triggers are in excluded_commands.csv), and the tongue click then runs it.
"""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import talon

if hasattr(talon, "test_mode"):
    from unittest.mock import MagicMock

    import pytest

    from trillium._boolean_print import boolean_print  # noqa: F401
    from trillium.plugin.repeater import repeater

    _RECALL = Path(__file__).resolve().parent.parent / "plugin" / "recall"
    _spec = importlib.util.spec_from_file_location(
        "click_dictation_under_test", _RECALL / "click_dictation.py"
    )
    click_dictation = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(click_dictation)

    # Each recall / herdr rule's trigger as Talon's `last_command()` reports it:
    # the rule text with its ^ / $ anchors dropped (live, `^pomodoro start$`
    # arrives as `pomodoro start`). The CSV rows keep the anchors as written in
    # recall.talon, so these only match if the repeater ignores anchors;
    # otherwise "<name> <prose>" clears the armed click and each tongue click
    # re-runs the recall instead of starting dictation.
    RECALL_TRIGGERS = [
        "<user.saved_window_names>",
        "<user.saved_window_names> {user.dictation_ender}",
        "<user.saved_window_names> <number_small>",
        "<user.saved_window_names> <user.raw_prose>",
        "{user.herdr_tab_alias}",
        "{user.herdr_tab_names}",
    ]

    @pytest.fixture(autouse=True)
    def _clean(talon_actions):
        talon_actions.user.clear_repeat_overrides()
        talon.scope.update({"mode": {"command"}})
        saved = repeater.excluded_commands_set
        with open(repeater.EXCLUDED_COMMANDS_PATH, newline="") as f:
            repeater.load_excluded_commands(f)
        yield
        repeater.excluded_commands_set = saved
        repeater.last_repeatable_cmd = None
        talon.scope.reset()

    def test_csv_excludes_every_recall_trigger():
        for trigger in RECALL_TRIGGERS:
            assert not repeater.should_track_command(trigger), trigger

    @pytest.mark.parametrize("trigger", RECALL_TRIGGERS)
    def test_recall_then_click_starts_dictation(talon_actions, trigger):
        dictate = MagicMock()
        talon_actions.register_test_action("user", "pondering_enable", dictate)
        # the recall focus succeeded and armed the click
        click_dictation.arm_click_dictation()
        # the repeater's post-phrase hook runs for the recall command
        talon_actions.register_test_action(
            "core",
            "last_command",
            lambda: (SimpleNamespace(trigger=trigger), None),
        )
        repeater.on_post_phrase(None)

        acted = repeater.repeat_last_repeatable()  # what noise_tongue_click calls

        dictate.assert_called_once_with()
        assert acted is True  # the sound is counted as a repeat only then

    def test_trackable_command_still_clears_override(talon_actions):
        dictate = MagicMock()
        talon_actions.register_test_action("user", "pondering_enable", dictate)
        click_dictation.arm_click_dictation()
        talon_actions.register_test_action(
            "core",
            "last_command",
            lambda: (SimpleNamespace(trigger="some other command"), None),
        )
        repeater.on_post_phrase(None)
        assert repeater.override_repeat_action is None

    def test_arm_never_raises(talon_actions):
        def boom(*a, **k):
            raise RuntimeError("x")

        talon_actions.register_test_action("user", "set_next_repeat_action", boom)
        click_dictation.arm_click_dictation()
