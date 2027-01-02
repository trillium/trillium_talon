"""
Recall Commands - Command resolution and window finding

Stateless utilities for:
- Finding windows by ID or re-matching by app/title/path
- Resolving stored command names to shell commands
- Polling a terminal until ready, then typing a command
"""

from talon import actions, ui

from .recall_state import ctx


def find_window_by_id(window_id: int) -> ui.Window:
    """Find a window by its ID across all apps.

    Kept for single-lookup callers (click handlers, revive), which need the
    live answer. A draw pass must NOT call this per saved window — use
    get_windows_by_id() once per draw instead (39 pills x full AX scan
    per draw was the dominant cron/canvas stall)."""
    if window_id is None:
        return None
    for a in ui.apps(background=False):
        for window in a.windows():
            if window.id == window_id:
                return window
    return None


# The last id -> window scan, for draw passes. Window ids are stable for a window's
# lifetime and .rect reads stay live, so a window opening or closing is what makes it
# wrong. The persistent overlay's background refresh replaces it every 2 s, which
# bounds how long a change that sent neither event can go unseen.
_window_id_cache: dict | None = None


def _invalidate_window_id_cache(*_args):
    global _window_id_cache
    _window_id_cache = None


ui.register("win_open", _invalidate_window_id_cache)
ui.register("win_close", _invalidate_window_id_cache)


def get_windows_by_id() -> dict:
    """The id -> window map for a draw pass, scanning only when there is none."""
    cached = _window_id_cache
    return snapshot_windows_by_id() if cached is None else cached


def snapshot_windows_by_id() -> dict:
    """Scan every app's windows once, and keep the map for get_windows_by_id().

    Skips dead/unnamed apps defensively; never raises into the draw callback.
    The first window wins on a duplicate id, as in find_window_by_id()."""
    global _window_id_cache
    by_id = {}
    try:
        apps = ui.apps(background=False)
    except Exception:
        return by_id
    for a in apps:
        try:
            wins = a.windows()
        except Exception:
            continue
        for w in wins:
            try:
                by_id.setdefault(w.id, w)
            except Exception:
                continue
    _window_id_cache = by_id
    return by_id


def rematch_window(info: dict) -> ui.Window:
    """Try to re-match a saved window by app name and path/title.
    Returns the matched window or None."""
    app_name = info.get("app")
    saved_path = info.get("path")
    saved_title = info.get("title", "")

    for a in ui.apps(background=False):
        if a.name != app_name:
            continue
        for window in a.windows():
            # Talon raises AttributeError("Could not get window rect.") for a
            # listed window it cannot measure; skipping it lets a later
            # window of the same app still match.
            try:
                rect = window.rect
            except AttributeError:
                continue
            if rect.width <= 0 or rect.height <= 0:
                continue
            # Match by path in title
            if saved_path and saved_path in window.title:
                return window
            # Match by title prefix
            if saved_title and window.title.startswith(saved_title):
                return window
    return None


def _resolve_command(stored: str) -> str | None:
    """Resolve a stored command to its shell command from the recall_commands list.
    The stored value can be either a spoken name (key) or a shell command (value).
    Tries key lookup first, then reverse lookup by value, then treats it as a
    literal shell command."""
    commands = ctx.lists.get("user.recall_commands", {})
    # Try as spoken name first (key -> value)
    if stored in commands:
        return commands[stored]
    # Try reverse lookup (maybe stored as the old resolved value)
    for _spoken, shell_cmd in commands.items():
        if shell_cmd == stored:
            return shell_cmd
    # Not in the list — treat as a literal shell command
    return stored


def _run_when_ready(window: ui.Window, command: str, path: str = None):
    """Type a command into a terminal window.
    If path is provided, prepends cd to ensure correct directory."""
    if path:
        full_cmd = f"cd {path} && {command}"
    else:
        full_cmd = command
    actions.user.switcher_focus_window(window)
    actions.sleep("50ms")
    actions.insert(full_cmd)
    actions.key("enter")
