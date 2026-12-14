"""Put the keyboard focus in an open prompt and confirm it is there.

Terminal sudo: checks only (focus_rules.py); it never switches tabs, and it
brings the sudo's terminal app forward only from Talon's own panel or the
grant's Touch ID window. The terminal app says which tty its focused tab is
on: WezTerm through its CLI, Terminal and iTerm2 through AppleScript (the
script goes in on stdin and only reads a tty name). After it answers, the app
in front is read again and the focused element's accessibility role must be
the terminal view's, not a find bar. terminal_recheck runs the whole check
again before every key.
Apple's prompt windows (SecurityAgent): finds the password field, presses
"Use Password…" when Touch ID hides the field, focuses the window and the
field, then confirms the focused element is that field.

Never types and never reads a password field's value.
"""

import json
import os
import subprocess
import time

from talon import ui

from ..sudo_prompt import sudo_procs
from . import focus_rules
from .grant_core import FocusResult

TALON_BUNDLE = "com.talonvoice.Talon"
TOUCH_ID_BUNDLE = "com.apple.LocalAuthentication.UIAgent"  # draws the Touch ID window before each grant
# The grant itself can bring these forward: a click on the panel, or the Touch ID window.
GRANTOR_FRONTS = {TALON_BUNDLE, TOUCH_ID_BUNDLE}
WEZTERM_BUNDLE = "com.github.wez.wezterm"
TERMINAL_BUNDLE = "com.apple.Terminal"
ITERM_BUNDLE = "com.googlecode.iterm2"
_APPLESCRIPT_TTY = {
    TERMINAL_BUNDLE: "tty of selected tab of front window",
    ITERM_BUNDLE: "tty of current session of current window",
}
SECURE_SUBROLE = "AXSecureTextField"
OSASCRIPT = "/usr/bin/osascript"


def check(rep):
    if rep.get("kind") == "terminal_sudo":
        return _terminal(rep)
    return _window(rep)


# ── terminal sudo ──


def _waiting(pid):
    """sudo is still at its prompt: running, childless, not stopped and in its terminal's foreground."""
    return pid in sudo_procs.waiting_sudo_pids()


def _run(args, script=None):
    try:
        out = subprocess.run(
            args, input=script, capture_output=True, text=True, timeout=3
        )
    except Exception:
        return None
    return out.stdout if out.returncode == 0 else None


def _wezterm_focused_tty(front, panes):
    """The tty of the pane focused in this WezTerm GUI, or None when WezTerm cannot say.
    panes caches pane id -> tty for one grant; it is refreshed for a pane it has not seen.
    """
    exe = os.path.join(os.path.dirname(front.exe or ""), "wezterm")
    if not os.path.exists(exe):
        return None
    try:
        clients = json.loads(
            _run([exe, "cli", "list-clients", "--format", "json"]) or "null"
        )
        focused = {
            c.get("focused_pane_id") for c in clients if c.get("pid") == front.pid
        }
    except Exception:
        return None
    if len(focused) != 1:
        return None
    pane = focused.pop()
    if pane not in panes:
        try:
            listed = json.loads(
                _run([exe, "cli", "list", "--format", "json"]) or "null"
            )
            panes.update({p.get("pane_id"): p.get("tty_name") for p in listed})
        except Exception:
            return None
    return panes.get(pane) or None


def _applescript_tty(bundle):
    script = f'tell application id "{bundle}" to get {_APPLESCRIPT_TTY[bundle]}'
    out = _run([OSASCRIPT, "-"], script)
    return (out or "").strip() or None


def _focused_tty(front, target):
    """(has_provider, tty or None) for the terminal app in front."""
    if front.bundle == WEZTERM_BUNDLE:
        return True, _wezterm_focused_tty(front, target.setdefault("wezterm_panes", {}))
    if front.bundle in _APPLESCRIPT_TTY:
        return True, _applescript_tty(front.bundle)
    return False, None


def _focus_role():
    try:
        return ui.focused_element().get("AXRole")
    except Exception:
        return None


def terminal_recheck(target):
    """ "" when the keys would still land at this sudo's prompt, else why not. Run before every key."""
    pid = target["sudo_pid"]
    waiting = _waiting(pid)
    front = ui.active_app()
    has_provider, pane_tty = False, None
    front_after, focus_role = front, None
    if front.pid in target["chain"]:
        has_provider, pane_tty = _focused_tty(front, target)
        # The provider can take a moment; the keys go to whatever is in front now.
        front_after = ui.active_app()
        focus_role = _focus_role()
    ok, reason = focus_rules.terminal_decision(
        sudo_waiting=waiting,
        sudo_tty=target["sudo_tty"],
        chain=target["chain"],
        front_pid=front.pid,
        front_name=front.name,
        has_provider=has_provider,
        pane_tty=pane_tty,
        front_pid_after=front_after.pid,
        view_role=focus_rules.TERMINAL_VIEW_ROLE.get(front.bundle),
        focus_role=focus_role,
    )
    target["reason"] = reason
    return "" if ok else reason


def _terminal(rep):
    pid = rep.get("pid")
    if not pid or not _waiting(pid):
        return FocusResult(False, "this sudo is no longer waiting for a password")
    chain = focus_rules.chain_pids(pid, sudo_procs.read_ps())
    front = ui.active_app()
    if front.bundle in GRANTOR_FRONTS:
        # The Grant click or the Touch ID window came forward; put the terminal back.
        for app in ui.apps():
            if app.pid in chain:
                app.focus()
                time.sleep(0.3)
                break
    target = {
        "kind": "terminal",
        "sudo_pid": pid,
        "sudo_tty": rep.get("tty"),
        "chain": chain,
    }
    why = terminal_recheck(target)
    if why:
        return FocusResult(False, why)
    front = ui.active_app()
    target.update(app=front, app_pid=front.pid)
    return FocusResult(True, target["reason"], target)


# ── Apple's prompt windows ──


def _find_window(rep):
    try:
        _, pid, wid = rep["key"].split(":")
        pid, wid = int(pid), int(wid)
    except Exception:
        return None, None
    for app in ui.apps(background=True):
        if app.pid == pid:
            for w in app.windows():
                if w.id == wid:
                    return app, w
    return None, None


def _fields(root, max_nodes=400):
    """(password field, name field, Use Password button) in a window's element tree."""
    secure = name = use_password = None
    stack = [root]
    seen = 0
    while stack and seen < max_nodes:
        el = stack.pop()
        seen += 1
        try:
            role = el.get("AXRole")
            subrole = el.get("AXSubrole")
        except Exception:
            continue
        if secure is None and (role == SECURE_SUBROLE or subrole == SECURE_SUBROLE):
            secure = el
        elif name is None and role == "AXTextField":
            name = el
        elif use_password is None and role == "AXButton":
            title = el.get("AXTitle") or ""
            if isinstance(title, str) and title.startswith("Use Password"):
                use_password = el
        try:
            stack.extend(reversed(list(el.children)))
        except Exception:
            pass
    return secure, name, use_password


def focused_on(field, window_id):
    """True when the keyboard focus is in this password field."""
    try:
        el = ui.focused_element()
    except Exception:
        return False
    try:
        if el == field:
            return True
    except Exception:
        pass
    try:
        return el.get("AXSubrole") == SECURE_SUBROLE and el.window_id == window_id
    except Exception:
        return False


def _window(rep):
    app, w = _find_window(rep)
    if w is None:
        return FocusResult(False, "the prompt window is gone")
    secure, name, use_password = _fields(w.element)
    if secure is None and use_password is not None:
        try:
            use_password.perform("AXPress")
        except Exception:
            pass
        time.sleep(0.6)
        secure, name, use_password = _fields(w.element)
    if secure is None:
        return FocusResult(
            False,
            "this prompt shows no password field (if it offers “Use Password…”, click it, then grant again)",
        )
    if name is not None:
        try:
            filled = bool((name.get("AXValue") or "").strip())
        except Exception:
            filled = True
        if not filled:
            return FocusResult(
                False,
                "the prompt's name field is empty; type your name there, then grant again",
            )
    if not focused_on(secure, w.id):
        try:
            w.focus()
        except Exception:
            pass
        time.sleep(0.2)
    if not focused_on(secure, w.id):
        try:
            secure.AXFocused = True
        except Exception:
            pass
        time.sleep(0.15)
    if not focused_on(secure, w.id):
        return FocusResult(
            False, "could not put the keyboard focus in the prompt's password field"
        )
    return FocusResult(
        True,
        "the keyboard focus is in the prompt's password field",
        {"kind": "window", "app": app, "field": secure, "window_id": w.id},
    )
