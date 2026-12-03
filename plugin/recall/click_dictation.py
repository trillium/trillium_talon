"""Arm the next tongue click to start click-to-dictate after a recall focus.

Saying a recall / herdr name focuses a window; the repeater's default click
would then re-run that recall. Arming an override hands the click to
`user.pondering_enable` instead. The recall / herdr trigger rows are in
trillium/plugin/repeater/excluded_commands.csv so the repeater's post-phrase
hook does not clear this override right after the command runs.
"""

from talon import actions


def arm_click_dictation():
    """Next tongue click starts click-to-dictate (never raises)."""
    try:
        actions.user.set_next_repeat_action("user", "pondering_enable", [])
    except Exception as e:
        print(f"[recall] arm click dictation failed: {e}")
