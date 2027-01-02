"""Saying a special key arms the next tongue click for click-to-dictate.

Intent (commit "special keys arm click-to-dictate and skip repeat/reverse"):
`<user.special_key>` presses the key and arms `user.dictation_mode` as the
repeat override, its rule is in excluded_commands.csv so the repeater's
post-phrase hook neither clears that override nor makes the key the repeat
target, and the tongue click then starts dictation.

A later choice: after a spoken "tab" alone, Reverse presses shift-tab, and the click still
starts dictation.

docs/sudo-grantor.md also promises that the grantor's `prompt grant` and
`prompt dismiss` are on the same exclusion list, so a repeat can never grant.
"""

import importlib
from types import SimpleNamespace

import talon

if hasattr(talon, "test_mode"):
    from unittest.mock import MagicMock

    import pytest

    from trillium._boolean_print import boolean_print  # noqa: F401
    from trillium.plugin.repeater import repeater

    keys = importlib.import_module("core.keys.keys")

    # Rule text exactly as written in core/keys/keys.talon.
    SPECIAL_KEY_TRIGGER = "<user.special_key>"
    # Rule text exactly as written in trillium/sudo_grantor/sudo_grantor_offer.talon.
    GRANTOR_TRIGGERS = ["prompt grant", "prompt dismiss"]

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

    def _post_phrase(talon_actions, trigger):
        talon_actions.register_test_action(
            "core", "last_command", lambda: (SimpleNamespace(trigger=trigger), None)
        )
        repeater.on_post_phrase(None)

    def test_special_key_presses_the_key(talon_actions):
        pressed = MagicMock()
        talon_actions.register_test_action("", "key", pressed)
        talon_actions.register_test_action("user", "dictation_mode", MagicMock())
        keys.Actions.press_special_key("escape")
        pressed.assert_called_once_with("escape")

    def test_special_key_then_click_starts_dictation(talon_actions):
        dictate = MagicMock()
        talon_actions.register_test_action("user", "dictation_mode", dictate)
        keys.Actions.press_special_key("escape")
        _post_phrase(talon_actions, SPECIAL_KEY_TRIGGER)

        repeater.repeat_last_repeatable()  # what noise_tongue_click calls

        dictate.assert_called_once_with()

    def test_special_key_is_never_the_repeat_target(talon_actions):
        _post_phrase(talon_actions, SPECIAL_KEY_TRIGGER)
        assert repeater.last_repeatable_cmd is None

    @pytest.fixture
    def pressed(talon_actions):
        keys_pressed = []
        talon_actions.register_test_action("", "key", keys_pressed.append)
        return keys_pressed

    def _say_volume_up_then(talon_actions, pressed, special_key):
        _post_phrase(talon_actions, "volume up")
        keys.Actions.press_special_key(special_key)
        _post_phrase(talon_actions, SPECIAL_KEY_TRIGGER)
        pressed.clear()

    def test_reverse_after_tab_presses_shift_tab(talon_actions, pressed):
        _say_volume_up_then(talon_actions, pressed, "tab")
        assert talon.actions.user.repeater_status()["reverse"]["label"] == "shift-tab"
        assert talon.actions.user.repeater_reverse_last() is True
        repeater.UserActions.noise_cmere()
        assert pressed == ["shift-tab", "shift-tab"]

    def test_a_click_after_tab_still_starts_dictation(talon_actions, pressed):
        dictate = MagicMock()
        talon_actions.register_test_action("user", "dictation_mode", dictate)
        _say_volume_up_then(talon_actions, pressed, "tab")
        repeater.UserActions.noise_tongue_click()
        dictate.assert_called_once_with()
        assert pressed == []

    def test_reverse_after_any_other_special_key_acts_on_the_command_before(
        talon_actions, pressed
    ):
        _say_volume_up_then(talon_actions, pressed, "enter")
        talon.actions.user.repeater_reverse_last()
        assert pressed == ["voldown"]

    def test_the_next_command_takes_reverse_back_from_tab(talon_actions, pressed):
        _say_volume_up_then(talon_actions, pressed, "tab")
        _post_phrase(talon_actions, "volume down")
        talon.actions.user.repeater_reverse_last()
        assert pressed == ["volup"]

    def test_asleep_the_cmere_presses_nothing_after_tab(talon_actions, pressed):
        """Asleep, the cmere re-launches pondering unless a sleep command armed it."""
        ponder = MagicMock()
        talon_actions.register_test_action("user", "pondering_enable", ponder)
        _say_volume_up_then(talon_actions, pressed, "tab")
        talon.actions.user.repeater_sleep_opposite()
        ponder.assert_called_once_with()
        assert pressed == []

    @pytest.mark.parametrize("trigger", GRANTOR_TRIGGERS)
    def test_grantor_commands_are_never_the_repeat_target(talon_actions, trigger):
        _post_phrase(talon_actions, trigger)
        assert repeater.last_repeatable_cmd is None
