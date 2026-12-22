"""Sudo and keychain prompt grantor: types the captain's password into a prompt
the detector found, after the captain's consent for that one prompt.

  - The detector (trillium/sudo_prompt) finds the prompt. The grantor shows a
    panel naming it, with Grant and Dismiss buttons, and turns on the voice
    commands "prompt grant" and "prompt dismiss" (sudo_grantor.talon).
  - Grant (click or voice) answers that prompt once: focus check, Touch ID,
    focus check again, native key presses, Return (grant_core.py has the
    rules). A spoken grant counts only when "prompt grant" is the whole
    phrase, freshly said: Talon's repeats (a tongue click, "twice", "repeat
    that", an ordinal) never grant. Both the click and the voice need the
    panel to have shown that prompt for a second.
  - The password is kept sealed by this Mac's Secure Enclave (se_store.py):
    only encrypted, under a key that works only after the captain's Touch ID,
    Apple Watch or login password, each time. It is saved through a
    hidden-answer dialog: "grantor password save".

Records go to the Talon log ("[sudo_grantor] ...") and ~/.talon/sudo_grants.jsonl.
They name the prompt and what happened, never the password.

Settings: user.sudo_grantor_enabled (default off; sudo_grantor_on.talon turns it on), user.sudo_grantor_post_to_app
(default off: keys go to the focused app; on: keys are posted to the prompt's
app process). See docs/sudo-grantor.md.
"""

import hmac
import json
import os
import subprocess
from datetime import datetime

from talon import Context, Module, actions, app, cron, imgui, settings, speech_system

from . import focus_live, grant_core, password_dialog, se_store, typist

RECORD_PATH = os.path.expanduser("~/.talon/sudo_grants.jsonl")
TAG = "user.sudo_grant_offer"

mod = Module()
mod.tag(
    "sudo_grant_offer",
    desc="A sudo or keychain prompt is waiting for the captain's grant",
)
mod.setting(
    "sudo_grantor_enabled",
    type=bool,
    default=False,
    desc="If true, Talon offers to type your saved password into each sudo or keychain prompt, after your consent "
    + "(turned on in sudo_grantor_on.talon)",
)
mod.setting(
    "sudo_grantor_post_to_app",
    type=bool,
    default=False,
    desc="If true, the grantor posts its key presses to the prompt's app process instead of the focused app",
)

ctx = Context()


def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _record(event, offer, message):
    line = {"time": _now(), "event": event, "key": offer.key}
    line.update(grant_core.safe_view(offer.rep))
    if message:
        line["message"] = message
    print(
        f"[sudo_grantor] {event}: {grant_core.describe(offer.rep)}"
        + (f" | {message}" if message else "")
    )
    try:
        with open(RECORD_PATH, "a") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError as e:
        print(f"[sudo_grantor] could not write {RECORD_PATH}: {e}")


def _note(message):
    print(f"[sudo_grantor] {message}")
    try:
        with open(RECORD_PATH, "a") as f:
            f.write(
                json.dumps(
                    {"time": _now(), "event": "note", "message": message},
                    ensure_ascii=False,
                )
                + "\n"
            )
    except OSError:
        pass


# What macOS shows in its Touch ID window: "<program> is trying to <reason>."
GRANT_REASON = "type your saved password into the prompt you granted"
LEAK_CHECK_REASON = "search Talon's logs and your shell history for your saved password"
ARGV_CHECK_REASON = "check that no command line held your saved password"


def _open_secret(reason):
    """The saved password after the captain's Touch ID, or None when none is saved.
    Raises grant_core.SecretUnavailable, with a fixed reason, when it cannot be opened.
    """
    try:
        return se_store.load(reason)
    except se_store.NotApproved as e:
        _note(f"the saved password stayed sealed: {e}")
        raise grant_core.SecretUnavailable(
            "Touch ID was cancelled, failed or timed out"
        ) from None
    except Exception as e:
        _note(f"opening the saved password failed: {e}")
        raise grant_core.SecretUnavailable(
            "the saved password could not be opened; see the Talon log"
        ) from None


def _load_secret():
    return _open_secret(GRANT_REASON)


def _secret_for_check(reason):
    try:
        return _open_secret(reason)
    except grant_core.SecretUnavailable:
        return None


def _type_secret(secret, target):
    try:
        post = bool(settings.get("user.sudo_grantor_post_to_app"))
    except Exception:
        post = False
    return typist.type_secret(secret, target, post_to_app=post)


grantor = grant_core.Grantor(focus_live.check, _load_secret, _type_secret, _record)

# The phrase being spoken now: a voice grant needs one of its own.
_phrase = grant_core.SpokenPhrase()


def _on_pre_phrase(j):
    try:
        _phrase.begin(j.get("phrase") or ())
    except Exception:
        _phrase.end()


def _on_post_phrase(j):
    _phrase.end()


speech_system.register("pre:phrase", _on_pre_phrase)
speech_system.register("post:phrase", _on_post_phrase)


# ── panel ──


@imgui.open(x=5, y=240)
def panel(gui: imgui.GUI):
    offer = grantor.current()
    if offer is None:
        grantor.mark_shown(None)
        gui.text("No prompt is waiting.")
        return
    grantor.mark_shown(offer)
    key, opened = offer.key, offer.opened
    gui.text("Sudo grantor")
    gui.line()
    gui.text(grant_core.describe(offer.rep))
    if offer.message:
        gui.text(offer.message)
    gui.spacer()
    if offer.grantable and offer.state not in ("typing", "sent"):
        # The password is opened only after consent and Touch ID; a grant
        # without a saved one says so.
        gui.text(
            "Say “prompt grant” or click Grant, then confirm with Touch ID, to type your saved password into it."
        )
        if gui.button("Grant"):
            cron.after("0ms", lambda: _consent(key, opened))
    gui.text("Say “prompt dismiss” to hide this.")
    if gui.button("Dismiss"):
        cron.after("0ms", lambda: _dismiss(key))


def _refresh_view():
    offer = grantor.current()
    if offer is None:
        grantor.mark_shown(None)
        if panel.showing:
            panel.hide()
        if ctx.tags:
            ctx.tags = []
        return
    want_tags = [TAG] if offer.grantable else []
    if ctx.tags != want_tags:
        ctx.tags = want_tags
    if not panel.showing:
        panel.show()


def _tick():
    try:
        enabled = settings.get("user.sudo_grantor_enabled")
    except Exception:
        enabled = False  # an unreadable setting keeps the grantor off
    try:
        reports = actions.user.sudo_prompts_open() if enabled else []
    except Exception as e:
        print(f"[sudo_grantor] could not read the detector: {e}")
        return
    grantor.sync(reports)
    _refresh_view()


def _consent(key=None, opened=None, phrase=None):
    """A click (key and open time of the offer it was drawn for) or a spoken grant (phrase)."""
    typed, message = grantor.consent(key, opened, phrase)
    _refresh_view()
    if not typed:
        actions.user.notify(f"Grantor: {message}", 5, 6)


def _dismiss(key):
    grantor.dismiss(key)
    _refresh_view()


@mod.action_class
class Actions:
    def sudo_grant():
        """Consent: type the saved password into the prompt the grantor panel shows, once"""
        _consent(phrase=_phrase)

    def sudo_grant_dismiss():
        """Hide the grantor panel for the prompt it shows; the prompt itself is left alone"""
        if grantor.shown is not None:
            _dismiss(grantor.shown[0])

    def sudo_grantor_password_save():
        """Save your password sealed by this Mac's Secure Enclave, typed into hidden dialogs"""
        try:
            se_store.helper()
        except Exception as e:
            _note(f"password not saved: {e}")
            actions.user.notify(
                "Grantor: the Secure Enclave helper could not be built; see the Talon log",
                5,
                8,
            )
            return
        first = password_dialog.ask(
            "Type your Mac password. Talon keeps it encrypted by this Mac's Secure Enclave; "
            + "each grant asks for your Touch ID."
        )
        if not first:
            actions.user.notify("Grantor: password not saved", 5, 4)
            return
        second = password_dialog.ask("Type the same password again.")
        if not second or not hmac.compare_digest(first.encode(), second.encode()):
            first = second = None
            actions.user.notify(
                "Grantor: the two passwords differ; nothing saved", 5, 6
            )
            _note("password not saved: the two entries differed")
            return
        second = None
        bad = typist.untypeable(first)
        if bad:
            first = None
            actions.user.notify(
                "Grantor: a character cannot be typed by a key press; nothing saved",
                5,
                8,
            )
            _note(
                f"password not saved: character {bad[0]} cannot be typed by a key press"
            )
            return
        try:
            se_store.save(first)
        except Exception as e:
            _note(f"password not saved: {e}")
            actions.user.notify("Grantor: password not saved; see the Talon log", 5, 6)
            return
        finally:
            first = None
        _note(
            f"password saved, sealed by the Secure Enclave in {se_store.SEALED_PATH}; it opens only after Touch ID"
        )
        actions.user.notify(
            "Grantor: password saved; each grant asks for your Touch ID", 5, 4
        )

    def sudo_grantor_password_forget():
        """Delete the grantor's sealed password"""
        try:
            removed = se_store.delete()
        except Exception as e:
            _note(f"deleting the sealed password failed: {e}")
            return
        _note("sealed password deleted" if removed else "no sealed password to delete")
        actions.user.notify(
            (
                "Grantor: password forgotten"
                if removed
                else "Grantor: no password was saved"
            ),
            5,
            4,
        )

    def sudo_grantor_leak_check(
        extra_paths: list = None, wezterm_panes: list = None
    ) -> dict:
        """Search logs, history files and WezTerm panes for the saved password, after Touch ID; returns place -> found, never the password"""
        return _leak_check(extra_paths or [], wezterm_panes or [])

    def sudo_grantor_argv_watch_start():
        """Start collecting every process's command line, in Talon's memory only, for the argument check"""
        _argv_watch_start()

    def sudo_grantor_argv_watch_stop() -> dict:
        """Stop collecting command lines and say, after Touch ID, whether any held the saved password; never returns the password"""
        return _argv_watch_stop()


# ── argument check: no process carries the password in its command line ──
#
# While on, it reads every process's command line (ps -axww) four times a
# second and keeps the distinct lines in memory, never on disk. On stop it
# reads the saved password, searches the lines for it, drops them and
# returns counts and found or not found; opening the password asks for Touch
# ID. ps shows the full command line of this user's processes; for other
# users' processes it shows only the name.

_argv = {"job": None, "lines": None, "samples": 0}


def _argv_sample():
    try:
        out = subprocess.run(
            ["/bin/ps", "-axww", "-o", "args="], capture_output=True, timeout=2
        ).stdout
    except Exception:
        return
    if _argv["lines"] is not None:
        _argv["lines"].update(out.splitlines())
        _argv["samples"] += 1


def _argv_watch_start():
    if _argv["job"] is not None:
        return
    _argv["lines"], _argv["samples"] = set(), 0
    _argv["job"] = cron.interval("250ms", _argv_sample)
    _note("argument check started")


def _argv_watch_stop():
    if _argv["job"] is not None:
        cron.cancel(_argv["job"])
        _argv["job"] = None
    lines, samples = _argv["lines"] or set(), _argv["samples"]
    _argv["lines"], _argv["samples"] = None, 0
    count = len(lines)
    secret = _secret_for_check(ARGV_CHECK_REASON)
    if not secret:
        _note("argument check: no password was opened")
        return {"samples": samples, "command_lines": count, "found": None}
    needle = secret.encode("utf-8")
    secret = None
    try:
        found = any(needle in line for line in lines)
    finally:
        needle = None
        lines.clear()
    result = {"samples": samples, "command_lines": count, "found": found}
    _note(
        f"argument check: {samples} samples of {count} distinct command lines; the password was {'FOUND' if found else 'not found'}"
    )
    return result


def _wezterm_text(pane_id):
    """A WezTerm pane's screen and scrollback, kept in memory only."""
    exe = "/Applications/WezTerm.app/Contents/MacOS/wezterm"
    try:
        out = subprocess.run(
            [
                exe,
                "cli",
                "get-text",
                "--pane-id",
                str(int(pane_id)),
                "--start-line",
                "-5000",
            ],
            capture_output=True,
            timeout=5,
        )
    except Exception:
        return None
    return out.stdout if out.returncode == 0 else None


def _leak_check(extra_paths, wezterm_panes):
    places = [
        os.path.expanduser(p)
        for p in (
            "~/.talon/talon.log",
            "~/.talon/talon.log.1",
            "~/.talon/sudo_prompts.jsonl",
            "~/.talon/sudo_grants.jsonl",
            "~/.zsh_history",
            "~/.bash_history",
            "~/.local/share/fish/fish_history",
        )
    ] + list(extra_paths)
    secret = _secret_for_check(LEAK_CHECK_REASON)
    if not secret:
        _note("leak check: no password was opened")
        return {}
    needle = secret.encode("utf-8")
    secret = None
    found = {}
    try:
        for path in places:
            if not os.path.isfile(path):
                continue
            found[path] = _file_has(path, needle)
        for pane in wezterm_panes:
            text = _wezterm_text(pane)
            if text is not None:
                found[f"WezTerm pane {pane}"] = needle in text
            text = None
    finally:
        needle = None
    hits = [p for p, hit in found.items() if hit]
    _note(
        f"leak check: searched {len(found)} places; the password was found in {len(hits)}"
        + (f": {hits}" if hits else "")
    )
    return found


def _file_has(path, needle, chunk=1 << 20):
    tail = b""
    with open(path, "rb") as f:
        while True:
            block = f.read(chunk)
            if not block:
                return False
            if needle in tail + block:
                return True
            tail = block[-(len(needle) - 1) :] if len(needle) > 1 else b""


def _on_ready():
    cron.interval("500ms", _tick)
    print(
        "[sudo_grantor] grantor started; it types only after your consent for each prompt"
    )


if app.platform == "mac":
    app.register("ready", _on_ready)
