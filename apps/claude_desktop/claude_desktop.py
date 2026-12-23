"""Say a Claude desktop permission button's label to press it.

While the Claude app (com.anthropic.claudefordesktop) is in front, once a second this
reads the buttons of the alert windows Claude raises and of the dialogs in its page,
and fills user.claude_prompt_button with each label's spoken form. Saying a form
exactly (claude_desktop.talon) presses that button with AXPress, found again by its
exact title at press time. Nothing is read or pressed while another app is in front.

Electron builds its page's accessibility tree only after AXManualAccessibility is
set on the app element; it is set when Claude comes to the front and cleared when
it leaves, so Claude pays for the full tree only while it is being listened to.
"""

import importlib.util
import os

from talon import Context, Module, actions, app, cron, ui

CLAUDE_BUNDLE = "com.anthropic.claudefordesktop"

# prompt_buttons.py has no Talon import and is shared with the tests; Talon loads
# this folder's files as separate modules, so it is loaded by path.
_spec = importlib.util.spec_from_file_location(
    "claude_prompt_buttons_pure",
    os.path.join(os.path.dirname(__file__), "prompt_buttons.py"),
)
_pure = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_pure)

mod = Module()
mod.list(
    "claude_prompt_button",
    desc="Spoken forms of the open Claude permission prompt's buttons",
)

ctx = Context()
ctx.matches = r"""
app.bundle: com.anthropic.claudefordesktop
"""
ctx.lists["user.claude_prompt_button"] = {}

_manual_set_pid = None


def _claude():
    try:
        front = ui.active_app()
    except Exception:
        return None
    return front if front and front.bundle == CLAUDE_BUNDLE else None


def _set_manual(front, on):
    try:
        front.element.set("AXManualAccessibility", on)
    except Exception as e:
        print(f"[claude_desktop] could not set AXManualAccessibility: {e}")


def _buttons(front):
    out = []
    try:
        windows = front.windows()
    except Exception:
        return out
    for w in windows:
        try:
            out.extend(_pure.find_buttons(w.element))
        except Exception as e:
            print(f"[claude_desktop] could not read a window: {e}")
    return out


def _tick():
    global _manual_set_pid
    front = _claude()
    if front is None:
        if _manual_set_pid is not None:
            _manual_set_pid = None
            for a in ui.apps(bundle=CLAUDE_BUNDLE):
                _set_manual(a, False)
        if ctx.lists["user.claude_prompt_button"]:
            ctx.lists["user.claude_prompt_button"] = {}
        return
    if _manual_set_pid != front.pid:
        _manual_set_pid = front.pid
        _set_manual(front, True)
    forms = _pure.spoken_buttons(_buttons(front))
    if forms != ctx.lists["user.claude_prompt_button"]:
        ctx.lists["user.claude_prompt_button"] = forms


@mod.action_class
class Actions:
    def claude_press_prompt_button(spoken: str):
        """Press the open Claude permission prompt's button whose spoken form this is"""
        front = _claude()
        title = ctx.lists["user.claude_prompt_button"].get(spoken)
        if front is None or title is None:
            return
        if not _pure.press(_buttons(front), title):
            actions.user.notify(f"Claude prompt: no single “{title}” button now", 3, 3)


def _on_ready():
    cron.interval("1s", _tick)


if app.platform == "mac":
    app.register("ready", _on_ready)
