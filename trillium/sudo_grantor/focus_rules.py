"""Where would the grantor's key presses land? The rules for a terminal sudo.

Keys go to the app in front and, inside it, to the focused tab or pane. The
password is typed only when all of these hold, checked before the first key
and again before every key and before Return:

  1. the sudo still waits for a password;
  2. the app in front holds the sudo: it is the sudo or one of the processes
     above it (the terminal app that owns its tty);
  3. the terminal app itself says which tty its focused tab or pane is on,
     and that tty is the sudo's. WezTerm says it through its CLI, Terminal
     and iTerm2 through AppleScript (focus_live.py). A terminal app with no
     such way is refused: the text on screen cannot prove which prompt it is;
  4. the same app is still in front after it answered;
  5. the keyboard focus inside that app is on its terminal view, not a find
     bar or another text field (TERMINAL_VIEW_ROLE).

Anything else is refused with the reason; a wrong tab would echo the password
on screen and could run it as a shell command.

Pure: no Talon import. focus_live.py does the reading.
"""

import os

# Terminal apps whose focused tty Talon can read exactly (focus_live.py).
TTY_TERMINALS = "WezTerm, Terminal or iTerm2"

# The accessibility role of the focused element when the keys go to the
# terminal itself. WezTerm exposes no view, only its window; a reading on this
# Mac, 2026-12-06, with a WezTerm tab focused: AXRole AXWindow, AXSubrole
# AXStandardWindow. Terminal and iTerm2 expose their terminal view as an
# AXTextArea; their find bars are search or text fields.
TERMINAL_VIEW_ROLE = {
    "com.github.wez.wezterm": "AXWindow",
    "com.apple.Terminal": "AXTextArea",
    "com.googlecode.iterm2": "AXTextArea",
}
_TEXT_INPUT_ROLES = {"AXTextField", "AXSearchField", "AXComboBox", "AXSecureTextField"}


def chain_pids(pid, rows):
    """pid and every process above it, from a ps table (sudo_procs.parse_ps)."""
    out = []
    seen = set()
    while pid in rows and pid not in seen and pid > 1:
        out.append(pid)
        seen.add(pid)
        pid = rows[pid]["ppid"]
    return out


def tty_name(tty):
    """'ttys049' from '/dev/ttys049', 'ttys049' or 's049'."""
    name = os.path.basename(tty or "")
    if name and not name.startswith("tty"):
        name = "tty" + name
    return name


def terminal_decision(
    *,
    sudo_waiting,
    sudo_tty,
    chain,
    front_pid,
    front_name,
    has_provider,
    pane_tty,
    front_pid_after,
    view_role,
    focus_role,
):
    """(ok, reason) for typing into a terminal sudo, one key at a time.

    chain: the sudo's pid and the pids above it. has_provider: whether the app
    in front can say which tty its focused tab is on. pane_tty: the tty it
    said, or None when it could not say. front_pid_after: the app in front,
    read again after it answered. view_role: the role its terminal view has
    (TERMINAL_VIEW_ROLE); focus_role: the role of the focused element, or None
    when it could not be read.
    """
    front = front_name or "another app"
    if not sudo_waiting:
        return False, "this sudo is no longer waiting for a password"
    want = tty_name(sudo_tty) if (sudo_tty or "").strip("?") else ""
    if not want:
        return False, "this sudo has no terminal to type into"
    if front_pid not in chain:
        return False, f"the terminal holding this sudo is not in front ({front} is)"
    if not has_provider:
        return (
            False,
            f"Talon cannot read which tab is focused in {front}; it types only into {TTY_TERMINALS}",
        )
    if front_pid_after != front_pid:
        return (
            False,
            f"another app came in front while {front} said which tab is focused",
        )
    if focus_role != view_role:
        if focus_role in _TEXT_INPUT_ROLES:
            return (
                False,
                f"a find bar or text field has the focus in {front}, not the terminal",
            )
        return False, f"the focus in {front} is not on its terminal view"
    if pane_tty is None:
        return False, f"could not read which tab is focused in {front}"
    have = tty_name(pane_tty)
    if have != want:
        return (
            False,
            f"the focused {front} tab is on {have}, but this sudo waits on {want}",
        )
    return True, f"the focused {front} tab is on {want}, where this sudo waits"
