"""Hold the dictation window open until a tongue click.

Talon cuts an utterance after `speech.timeout` seconds of silence and decodes it
only then. While the tag `user.dictation_hold` is on, a context raises that
timeout to HOLD_TIMEOUT_S, so pauses stay inside one utterance. The tongue click
clears the tag; `speech.timeout` falls back to its normal value, the VAD closes
the window within about 0.1 s and Talon types the whole dictation once.

Only the setting changes. Never spawn a second VAD in the live Talon: its
`Vad.close()` leaves the native capture thread running (TRT-31).

A spoken end word cannot close a held window, because the decoder hears nothing
until the window closes; a sound, key or action can.
"""

from talon import Context, Module, actions, cron

from ..voice_activity import recorder as voice_activity

HOLD_TIMEOUT_S = 600

mod = Module()
mod.tag(
    "dictation_hold",
    desc="Dictation window held open: speech.timeout is raised until a tongue click",
)

toggle_ctx = Context()

# Three `and` clauses outrank repeater.py's single-clause tongue-click override.
hold_ctx = Context()
hold_ctx.matches = r"""
tag: user.dictation_hold
and tag: user.parrot_on
and mode: dictation
"""

# The timeout rides the tag alone, so a hold without parrot still gets the cap
# in start() instead of an unbounded silent window.
hold_settings_ctx = Context()
hold_settings_ctx.matches = r"""
tag: user.dictation_hold
"""
hold_settings_ctx.settings = {"speech.timeout": HOLD_TIMEOUT_S}

_cap_job = None


def is_holding() -> bool:
    return "user.dictation_hold" in toggle_ctx.tags


def _cancel_cap():
    global _cap_job
    if _cap_job is not None:
        cron.cancel(_cap_job)
        _cap_job = None


def start():
    """Enter dictation mode and hold the window open."""
    global _cap_job
    if is_holding():
        return
    actions.user.dictation_mode()
    toggle_ctx.tags = ["user.dictation_hold"]
    # A forgotten hold ends itself when the held window would reach its limit.
    _cap_job = cron.after(f"{HOLD_TIMEOUT_S}s", end)
    print(
        f"[dictation_hold] holding — speech.timeout {HOLD_TIMEOUT_S}s until tongue click"
    )


def end():
    """Release the hold: the timeout returns to normal and the window closes."""
    global _cap_job
    _cap_job = None
    if not is_holding():
        return
    _cancel_cap()
    toggle_ctx.tags = []
    print("[dictation_hold] released — window closes at the normal timeout")


@mod.action_class
class Actions:
    def dictation_hold_start():
        """Enter dictation mode and keep the dictation window open until a tongue click"""
        start()

    def dictation_hold_end():
        """Close a held dictation window so Talon types it"""
        end()


@hold_ctx.action_class("user")
class HoldNoiseActions:
    def noise_tongue_click():
        voice_activity.sound("tongue-click", "finish")
        end()
