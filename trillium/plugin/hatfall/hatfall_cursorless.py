"""Spoken Cursorless sentences reach the Hatfall game page instead of an editor.

While a browser window titled "Hatfall" is in front, the `user.cursorless` tag is on, so
Talon's normal Cursorless captures match. Cursorless-talon turns each match into a
`cursorless.command` call through `private_cursorless_run_rpc_command_*`; here those three
actions type the spoken words into the page's sentence box and press Enter, and the game's
own parser makes one turn of them (web/hatfall in game-mechanics-ideas).

The words, not the command JSON, are sent: the page parses the live settings' spoken forms
and letter words itself, so nothing is lost or re-mapped, and the JSON would need a second
parser in the page. The page needs its sentence box focused to receive them.
"""

from typing import Any

from talon import Context, actions, speech_system

CURSORLESS_COMMAND_ID = "cursorless.command"

ctx = Context()

# Chrome and Edge add " - Google Chrome" style suffixes; Safari and Firefox may add none.
ctx.matches = r"""
win.title: /^Hatfall( [-–—] .*)?$/
"""
ctx.tags = ["user.cursorless"]

_phrase_count = 0
_last_sent_phrase = 0


def _on_pre_phrase(_phrase: dict) -> None:
    global _phrase_count
    _phrase_count += 1


speech_system.register("pre:phrase", _on_pre_phrase)


def send_to_page(command_id: str, arg1: Any = None) -> dict:
    """Type the phrase's spoken words into the page and press Enter, once per phrase.

    A phrase can hold several Cursorless commands, and each reports the whole phrase as its
    spoken form, so only the first one of a phrase sends it; the game reads the whole
    sentence. Anything but `cursorless.command` is an editor command (settings, sidebar,
    cheat sheet) with nothing to do in a game page.
    """
    global _last_sent_phrase
    if command_id != CURSORLESS_COMMAND_ID or not isinstance(arg1, dict):
        return {}
    spoken_form = arg1.get("spokenForm")
    if not spoken_form or _last_sent_phrase == _phrase_count:
        return {}
    _last_sent_phrase = _phrase_count
    actions.insert(spoken_form)
    actions.key("enter")
    return {}


@ctx.action_class("user")
class Actions:
    def private_cursorless_run_rpc_command_and_wait(
        command_id: str, arg1: Any = None, arg2: Any = None
    ):
        send_to_page(command_id, arg1)

    def private_cursorless_run_rpc_command_no_wait(
        command_id: str, arg1: Any = None, arg2: Any = None
    ):
        send_to_page(command_id, arg1)

    def private_cursorless_run_rpc_command_get(
        command_id: str, arg1: Any = None, arg2: Any = None
    ) -> Any:
        # cursorless-talon reads `"fallback" in response`, so a dict, never None.
        return send_to_page(command_id, arg1)
