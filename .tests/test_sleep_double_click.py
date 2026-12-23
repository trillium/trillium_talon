"""Double tongue-click while asleep enters dictation (talon-7zw)."""

import talon

if hasattr(talon, "test_mode"):
    from unittest.mock import MagicMock

    import pytest

    from trillium._boolean_print import boolean_print  # noqa: F401
    from trillium.plugin.repeater import repeater, sleep_double_click  # noqa: F401

    @pytest.fixture
    def env(talon_actions, talon_settings, monkeypatch):
        talon_settings.set("user.double_pop_speed_minimum", 0.1)
        talon_settings.set("user.double_pop_speed_maximum", 0.3)
        dictation = MagicMock()
        talon_actions.register_test_action("user", "dictation_mode", dictation)
        talon_actions.user.clear_repeat_overrides()
        clock = {"t": 100.0}
        monkeypatch.setattr(sleep_double_click.time, "perf_counter", lambda: clock["t"])
        sleep_double_click.time_last_click = 0.0
        return talon_actions, dictation, clock

    def _click(actions, clock, advance):
        clock["t"] += advance
        actions.user.sleep_tongue_click()

    def test_two_clicks_in_window_enter_dictation(env):
        actions, dictation, clock = env
        _click(actions, clock, 0)
        _click(actions, clock, 0.2)
        dictation.assert_called_once_with()

    def test_single_click_does_not(env):
        actions, dictation, clock = env
        _click(actions, clock, 0)
        dictation.assert_not_called()

    def test_two_clicks_outside_window_do_not(env):
        actions, dictation, clock = env
        _click(actions, clock, 0)
        _click(actions, clock, 0.5)
        _click(actions, clock, 0.05)
        dictation.assert_not_called()

    def test_third_click_after_double_does_not_retrigger(env, counted_sounds):
        actions, dictation, clock = env
        _click(actions, clock, 0)
        _click(actions, clock, 0.2)
        _click(actions, clock, 0.2)
        dictation.assert_called_once_with()
        # Intent (the ask): count sound interactions and what each did. These clicks had
        # no armed override, so only the double click did anything.
        assert counted_sounds() == [
            ("tongue-click", "none"),
            ("tongue-click", "wake"),
            ("tongue-click", "none"),
        ]

    def test_first_click_still_consumes_armed_override(env):
        actions, dictation, clock = env
        submit = MagicMock()
        actions.register_test_action("user", "click_submit_now", submit)
        actions.user.set_next_repeat_action(
            "user", "click_submit_now", [], debounce_s=0.0
        )
        _click(actions, clock, 0)
        submit.assert_called_once_with()
        dictation.assert_not_called()
