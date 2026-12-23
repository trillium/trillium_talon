"""Double tongue-click while asleep enters dictation mode.

Bound from repeater_sleep.talon. The first click keeps its existing behavior
(consume an armed repeat override, otherwise nothing). A second click inside
the `double_pop_speed_minimum`..`double_pop_speed_maximum` window (declared in
core/modes/sleep_mode_pop_twice_to_wake.py) wakes straight into dictation.
"""

import time

from talon import Module, actions, settings

from ...voice_activity import recorder as voice_activity

mod = Module()

_DEFAULT_MIN = 0.1
_DEFAULT_MAX = 0.3

time_last_click = 0.0


def _window():
    lo = settings.get("user.double_pop_speed_minimum")
    hi = settings.get("user.double_pop_speed_maximum")
    return (_DEFAULT_MIN if lo is None else lo, _DEFAULT_MAX if hi is None else hi)


@mod.action_class
class Actions:
    def sleep_tongue_click():
        """Sleep-mode tongue-click: second click in the double window enters dictation"""
        global time_last_click
        now = time.perf_counter()
        lo, hi = _window()
        if lo <= now - time_last_click <= hi:
            time_last_click = 0.0
            voice_activity.sound("tongue-click", "wake")
            actions.user.dictation_mode()
            return
        time_last_click = now
        actions.user.repeater_sleep_repeat()
