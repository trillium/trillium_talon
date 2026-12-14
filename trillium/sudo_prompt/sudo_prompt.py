"""Sudo and keychain prompt detector - reads prompts, never answers them.

Every second it looks for:
  1. Windows of Apple's prompt programs (SecurityAgent: admin and keychain
     prompts; coreautha: Touch ID prompts). It reads their text and button
     titles through accessibility and names the prompt from Apple's wording
     (prompt_text.py). For admin and Touch ID prompts it then reads authd's log
     (authd_log.py) for the program path, its process ID and the right asked for.
  2. Terminal sudo commands waiting at "Password:" (sudo_procs.py).

Each prompt is reported when it opens and when it closes: a line in the Talon
log ("[sudo_prompt] ..."), a JSON line in ~/.talon/sudo_prompts.jsonl, and a
notice on screen (user.notify, level 4) while it is open.

Read only: it never types, clicks, presses a button or fills a field.
Settings: user.sudo_prompt_detector_enabled, user.sudo_prompt_detector_notify.
See docs/sudo-prompt-detector.md.
"""

import json
import os
import time
from datetime import datetime

from talon import Module, actions, app, cron, settings, ui

from . import authd_log, prompt_text, sudo_procs

REPORT_PATH = os.path.expanduser("~/.talon/sudo_prompts.jsonl")
NOTIFY_LEVEL = 4
SUDO_SETTLE_SECONDS = (
    1.0  # a childless sudo younger than this may be about to start its command
)

mod = Module()
mod.setting(
    "sudo_prompt_detector_enabled",
    type=bool,
    default=True,
    desc="If true, Talon watches for sudo, admin, keychain and Touch ID prompts and reports them (read only)",
)
mod.setting(
    "sudo_prompt_detector_notify",
    type=bool,
    default=True,
    desc="If true, an open prompt the detector found is also shown on screen",
)

_open = {}  # key -> report, for prompts open now
_sudo_first_seen = {}  # sudo pid -> monotonic time first seen without a child
_reader = authd_log.LogReader(seconds=300)
_awaiting_log = set()  # keys of window prompts waiting for the authd read
_notice_shown = False


def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def summary(rep):
    """One line naming the prompt, who asked and what it asks for."""
    parts = [rep.get("label", "Prompt")]
    if rep.get("asker"):
        parts.append(f"asked by {rep['asker']}")
    if rep.get("program"):
        pid = rep.get("program_pid") or rep.get("pid")
        pid = f" [{pid}]" if pid else ""
        parts.append(f"program {rep['program']}{pid}")
    if rep.get("asks_for"):
        parts.append(f"asks for {rep['asks_for']}")
    if rep.get("rights"):
        parts.append("right " + ", ".join(rep["rights"]))
    if rep.get("folder"):
        parts.append(f"in {rep['folder']}")
    if rep.get("terminal_app"):
        parts.append(f"terminal {rep['terminal_app']}")
    if rep.get("answer_with"):
        parts.append(f"answer: {rep['answer_with']}")
    return " | ".join(parts)


def _notice_text(rep):
    who = rep.get("asker") or os.path.basename(rep.get("program") or "") or "A program"
    text = f"{rep.get('label', 'Prompt')}: {who} asks for {rep.get('asks_for') or 'your approval'}"
    return text if len(text) <= 140 else text[:139] + "…"


def _record(event, rep):
    line = dict(rep, event=event, time=_now())
    print(f"[sudo_prompt] {event}: {summary(rep)}")
    try:
        with open(REPORT_PATH, "a") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError as e:
        print(f"[sudo_prompt] could not write {REPORT_PATH}: {e}")


def _refresh_notice():
    global _notice_shown
    try:
        want = settings.get("user.sudo_prompt_detector_notify")
    except Exception:
        want = True
    if want and _open:
        newest = max(_open.values(), key=lambda r: r.get("opened", 0))
        actions.user.notify(_notice_text(newest), NOTIFY_LEVEL, 0)
        _notice_shown = True
    elif _notice_shown:
        actions.user.notify_hide(NOTIFY_LEVEL)
        _notice_shown = False


def _open_prompt(key, rep):
    rep["key"] = (
        key  # sudo:<pid> or window:<pid>:<window id>; the grantor finds the prompt by it
    )
    rep["opened"] = time.time()
    _open[key] = rep
    _record("open", rep)


def _close_missing(current):
    closed = [k for k in _open if k not in current]
    for key in closed:
        rep = _open.pop(key)
        _awaiting_log.discard(key)
        rep["open_seconds"] = round(time.time() - rep.get("opened", time.time()), 1)
        _record("closed", rep)
    return bool(closed)


def _app_for(name):
    """A running app with this display name: (pid, executable), or (None, "")."""
    if not name:
        return None, ""
    try:
        for a in ui.apps(background=True):
            if a.name == name:
                return a.pid, a.exe or ""
    except Exception:
        pass
    return None, ""


def _scan_windows(current):
    changed = False
    for a in ui.apps(background=True):
        if a.bundle not in prompt_text.PROMPT_BUNDLES:
            continue
        try:
            windows = a.windows()
        except Exception:
            windows = []
        for w in windows:
            key = f"window:{a.pid}:{w.id}"
            if key in _open:
                current.add(key)
                continue
            try:
                texts, buttons = prompt_text.walk_window(w.element)
            except Exception as e:
                texts, buttons = [], []
                print(f"[sudo_prompt] could not read a {a.name} window: {e}")
            rep = prompt_text.read_prompt(texts, buttons, a.bundle)
            if rep is None:
                if a.bundle != "com.apple.SecurityAgent":
                    continue
                rep = prompt_text.read_prompt(
                    ["(window text could not be read)"], (), a.bundle
                )
            rep["window_title"] = w.title or ""
            rep["source_pid"] = a.pid
            pid, exe = _app_for(rep.get("asker"))
            if pid:
                rep["program_pid"], rep["program"] = pid, exe
            current.add(key)
            _open_prompt(key, rep)
            changed = True
            if not rep["kind"].startswith("keychain"):
                _awaiting_log.add(key)
                _reader.start()
    return changed


def _scan_sudo(current):
    now = time.monotonic()
    waiting = (
        sudo_procs.waiting_sudo_pids()
    )  # not a stopped (Ctrl-Z) or background sudo
    for pid in list(_sudo_first_seen):
        if pid not in waiting:
            del _sudo_first_seen[pid]
    ready = []
    for pid in waiting:
        first = _sudo_first_seen.setdefault(pid, now)
        if now - first >= SUDO_SETTLE_SECONDS:
            ready.append(pid)
            current.add(f"sudo:{pid}")
    new = [pid for pid in ready if f"sudo:{pid}" not in _open]
    if not new:
        return False
    rows = sudo_procs.read_ps()
    for pid in new:
        rep = sudo_procs.describe_waiting_sudo(pid, rows)
        if rep is None:
            current.discard(f"sudo:{pid}")
            continue
        rep["folder"] = sudo_procs.cwd_of(pid) or (
            sudo_procs.cwd_of(rep["program_pid"]) if rep.get("program_pid") else ""
        )
        rep["pid"] = pid
        _open_prompt(f"sudo:{pid}", rep)
    return True


def _apply_log(events):
    """Name the program behind the newest open admin or Touch ID prompt."""
    if not _awaiting_log:
        return False
    found = authd_log.open_prompts(events)
    changed = False
    for key in list(_awaiting_log):
        _awaiting_log.discard(key)
        rep = _open.get(key)
        if not rep or not found:
            continue
        req = found[0]
        if req["client"]:
            rep["program"], rep["program_pid"] = req["client"], req["pid"]
        rep["rights"] = req["rights"]
        rep["authd_engine"] = req["engine"]
        _record("named", rep)
        changed = True
    return changed


def _tick():
    try:
        if not settings.get("user.sudo_prompt_detector_enabled"):
            if _open:
                _close_missing(set())
                _refresh_notice()
            return
    except Exception:
        pass
    current = set()
    changed = False
    try:
        changed |= _scan_windows(current)
    except Exception as e:
        print(f"[sudo_prompt] window scan failed: {e}")
        current |= {k for k in _open if k.startswith("window:")}
    try:
        changed |= _scan_sudo(current)
    except Exception as e:
        print(f"[sudo_prompt] sudo scan failed: {e}")
        current |= {k for k in _open if k.startswith("sudo:")}
    events = _reader.tick()
    if events is not None:
        changed |= _apply_log(events)
    changed |= _close_missing(current)
    if changed:
        _refresh_notice()


@mod.action_class
class Actions:
    def sudo_prompts_open() -> list:
        """Reports for the sudo, admin, keychain and Touch ID prompts open now (read only)"""
        return [dict(r) for r in _open.values()]

    def sudo_prompts_show():
        """Show the newest open prompt on screen again and print every open prompt to the Talon log"""
        for rep in _open.values():
            print(f"[sudo_prompt] open now: {summary(rep)}")
        if _open:
            newest = max(_open.values(), key=lambda r: r.get("opened", 0))
            actions.user.notify(_notice_text(newest), NOTIFY_LEVEL, 0)
        else:
            actions.user.notify("No sudo or keychain prompt is open", NOTIFY_LEVEL, 3)


def _on_ready():
    cron.interval("1s", _tick)
    print("[sudo_prompt] detector started (read only)")


if app.platform == "mac":
    app.register("ready", _on_ready)
