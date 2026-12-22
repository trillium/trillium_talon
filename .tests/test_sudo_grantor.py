"""Sudo and keychain prompt grantor (trillium/sudo_grantor).

Intents, from the captain's approved plan and words:
- "The tool will handle my password when I give consent": nothing is typed or
  read before consent, and one consent answers one prompt once.
- The approved spec: check that the prompt still has focus before typing; a
  refused focus types nothing and never reads the password.
- The goal: no secret on any command line, log, file or screen; records and
  messages never carry the password, even when typing fails.
- The approved plan: a Touch ID prompt can only be answered by a finger.
- Review findings on grantor version 3: a voice grant counts once, for "prompt grant"
  said on its own, so Talon's repeats never grant; a click or voice grant needs the
  panel to have shown that prompt for a second; a terminal grant needs the same app
  in front after it answered and the focus on its terminal view, not a find bar.
- Review finding on version 3 (second review): the readers that ask WezTerm, Terminal
  and iTerm2 which tab is focused must themselves be tested.
- The captain's choice for the saved password, "type my real password, saved in some
  more secure way": it is kept sealed by this Mac's Secure Enclave and opens only after
  the captain's Touch ID, which comes after the focus check; a cancelled Touch ID types
  nothing, and the focus is checked again after it. The password reaches the helper
  only on its stdin and leaves it only on its stdout, never in its arguments.

Fixtures are the detector's real readings from this Mac (.tests/fixtures/sudo_prompt/)
and Apple's prompt wording from macOS 26.3. The live checks with real prompts
are recorded in the task's validation record; see docs/sudo-grantor.md.
"""

import json
import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from trillium.sudo_grantor import focus_rules, grant_core, se_store
from trillium.sudo_prompt import prompt_text, sudo_procs

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).parent / "fixtures" / "sudo_prompt"
PKG = ROOT / "trillium" / "sudo_grantor"

SECRET = (
    "c0rrect-H0rse!battery staple"  # stands for the captain's password in these tests
)


def _fill(template, values):
    out = template
    for i, v in enumerate(values, 1):
        out = out.replace(f"%{i}$@", v, 1)
    return re.sub(r"%@", lambda _m: values.pop(0) if values else "", out)


def wording():
    return json.loads((FIXTURES / "apple_prompt_wording_macos26.3.json").read_text())


def waiting_sudo_report():
    """The detector's report for the real `sudo -k -v` reading, as sudo_prompts_open() returns it."""
    rows = sudo_procs.parse_ps(
        (FIXTURES / "ps_sudo_waiting_2026-12-05.txt").read_text()
    )
    rep = sudo_procs.describe_waiting_sudo(32747, rows)
    rep.update(pid=32747, key="sudo:32747", opened=1796529000.0)
    return rep


def admin_prompt_report():
    rep = prompt_text.read_prompt(
        [
            _fill("%1$@ wants to make changes.", ["Tailscale"]),
            "Enter your password to allow this.",
        ],
        ["Cancel", "OK"],
        "com.apple.SecurityAgent",
    )
    rep.update(key="window:612:4117", opened=1796529010.0, source_pid=612)
    return rep


def touch_id_report():
    w = wording()["coreautha"]
    rep = prompt_text.read_prompt(
        [
            _fill(w["APP_ASKING_AUTH"], ["sudo", "authenticate as an administrator"]),
            w["TOUCH_ID_AUTH"],
        ],
        [w["CANCEL"]],
        "com.apple.LocalAuthentication.UIAgent",
    )
    rep.update(key="window:640:4120", opened=1796529020.0)
    return rep


class Harness:
    """The grantor with recording stand-ins for its focus check, password store and keys.

    focus_ok: True, False, or one answer per focus check in order. secret: what opening
    the saved password gives, or the SecretUnavailable it raises."""

    def __init__(self, focus_ok=True, secret=SECRET, typed=None, type_error=None):
        self.focus_ok = focus_ok
        self.secret = secret
        self.typed = typed or grant_core.TypeResult(received=True, returned=True)
        self.type_error = type_error
        self.focus_calls, self.secret_reads, self.typed_into, self.records = (
            [],
            0,
            [],
            [],
        )
        self.calls = []
        self.clock = 100.0
        self.g = grant_core.Grantor(
            self.focus, self.load, self.type, self.record, now=lambda: self.clock
        )

    def focus(self, rep):
        self.calls.append("focus")
        self.focus_calls.append(rep["key"])
        ok = self.focus_ok.pop(0) if isinstance(self.focus_ok, list) else self.focus_ok
        if ok:
            return grant_core.FocusResult(True, "ok", {"key": rep["key"]})
        return grant_core.FocusResult(
            False, "the terminal holding this sudo is not in front (Google Chrome is)"
        )

    def load(self):
        self.calls.append("open")
        self.secret_reads += 1
        if isinstance(self.secret, Exception):
            raise self.secret
        return self.secret

    def type(self, secret, target):
        self.calls.append("type")
        if self.type_error:
            raise self.type_error
        self.typed_into.append((target["key"], secret))
        return self.typed

    def record(self, event, offer, message):
        self.records.append(
            json.dumps(
                {
                    "event": event,
                    "key": offer.key,
                    "message": message,
                    **grant_core.safe_view(offer.rep),
                }
            )
        )


# ── consent ──


def test_nothing_is_typed_or_read_before_consent():
    h = Harness()
    h.g.sync([waiting_sudo_report(), admin_prompt_report()])
    h.clock += 60
    h.g.sync([waiting_sudo_report(), admin_prompt_report()])
    assert set(h.g.offers) == {"sudo:32747", "window:612:4117"}
    assert h.focus_calls == [] and h.secret_reads == 0 and h.typed_into == []


def test_one_consent_answers_only_the_prompt_it_was_given_for():
    h = Harness()
    h.g.sync([waiting_sudo_report(), admin_prompt_report()])
    typed, _ = h.g.grant("sudo:32747")
    assert typed
    assert h.typed_into == [("sudo:32747", SECRET)]
    # The sudo closed; the admin prompt still waits for its own consent.
    h.g.sync([admin_prompt_report()])
    h.clock += 60
    h.g.sync([admin_prompt_report()])
    assert h.typed_into == [("sudo:32747", SECRET)]
    assert h.g.offers["window:612:4117"].state == "waiting"


def test_a_grant_applies_to_the_prompt_the_panel_showed_not_a_newer_one():
    # Review finding: a click's consent must not reach a prompt that became current after the captain looked.
    h = Harness()
    shown = waiting_sudo_report()
    h.g.sync(
        [shown, admin_prompt_report()]
    )  # the admin prompt opened later and is now current
    assert h.g.grant(shown["key"], shown["opened"])[0]
    assert h.typed_into == [("sudo:32747", SECRET)]
    # The same sudo key, reopened after the panel drew it: that consent no longer applies.
    h2 = Harness()
    h2.g.sync([waiting_sudo_report()])
    h2.g.sync([dict(waiting_sudo_report(), opened=1796529300.0)])
    typed, message = h2.g.grant(shown["key"], shown["opened"])
    assert not typed
    assert (
        message
        == "Nothing typed: the prompt you granted closed and another opened in its place."
    )
    assert h2.focus_calls == [] and h2.secret_reads == 0 and h2.typed_into == []


def shown_for(h, seconds):
    """The panel draws the current offer, then the clock moves on by seconds."""
    h.g.mark_shown(h.g.current())
    h.clock += seconds


def test_a_repeat_after_a_voice_grant_types_nothing_into_the_next_prompt():
    # Review finding (replay consent): a tongue click runs the last command between phrases;
    # "twice", "repeat that" or an ordinal run it inside a phrase of their own words.
    h = Harness()
    phrase = grant_core.SpokenPhrase()
    h.g.sync([waiting_sudo_report()])
    shown_for(h, 2)
    phrase.begin(["prompt", "grant"])
    assert h.g.consent(phrase=phrase)[0]
    # The sudo closed; a second prompt is on the panel. The same utterance grants once.
    h.g.sync([admin_prompt_report()])
    shown_for(h, 2)
    assert not h.g.consent(phrase=phrase)[0]
    phrase.end()
    typed, message = h.g.consent(
        phrase=phrase
    )  # a tongue click: no phrase is being spoken
    assert (
        not typed
        and message
        == "Nothing typed: say “prompt grant” on its own; a repeat does not count."
    )
    for words in (["twice"], ["repeat", "that"], ["second"]):
        phrase.begin(words)
        assert not h.g.consent(phrase=phrase)[0]
        phrase.end()
    assert h.typed_into == [("sudo:32747", SECRET)]
    assert (
        h.focus_calls == ["sudo:32747", "sudo:32747"] and h.secret_reads == 1
    )  # before and after Touch ID
    assert (
        sum(
            '"event": "not_consent"' in r and '"key": "window:612:4117"' in r
            for r in h.records
        )
        == 5
    )
    # A "prompt grant" phrase that ended without running the grant (aborted) leaves nothing behind.
    phrase.begin(["prompt", "grant"])
    phrase.end()
    assert not h.g.consent(phrase=phrase)[0]
    assert h.typed_into == [("sudo:32747", SECRET)]
    # Said again, on its own, it answers the second prompt.
    phrase.begin(["Prompt", "Grant"])
    assert h.g.consent(phrase=phrase)[0]
    assert h.typed_into[-1] == ("window:612:4117", SECRET)


def test_a_grant_waits_until_the_panel_has_shown_the_prompt_for_a_second():
    # Review finding: a click, like a spoken grant, must not reach a prompt that just took the panel.
    h = Harness()
    sudo = waiting_sudo_report()
    h.g.sync([sudo])
    shown_for(h, 0.5)
    typed, message = h.g.consent(sudo["key"], sudo["opened"])
    assert (
        not typed
        and message
        == "Nothing typed: the panel showed this prompt less than a second ago."
    )
    phrase = grant_core.SpokenPhrase()
    phrase.begin(["prompt", "grant"])
    assert not h.g.consent(phrase=phrase)[0]
    assert h.focus_calls == [] and h.secret_reads == 0
    # A click made on the sudo's drawing after the admin prompt took the panel.
    h.g.sync([sudo, admin_prompt_report()])
    shown_for(h, 2)
    typed, message = h.g.consent(sudo["key"], sudo["opened"])
    assert (
        not typed and message == "Nothing typed: the panel changed to another prompt."
    )
    assert h.typed_into == []
    h.g.dismiss("window:612:4117")
    shown_for(h, 1.0)
    assert h.g.consent(sudo["key"], sudo["opened"])[0]
    assert h.typed_into == [("sudo:32747", SECRET)]


def test_a_closed_prompt_is_recorded_as_closed_never_as_accepted():
    # Review finding: a cancel also closes a prompt, so closing proves no acceptance.
    h = Harness()
    h.g.sync([waiting_sudo_report(), admin_prompt_report()])
    h.g.grant("sudo:32747")
    h.g.sync([])
    events = {json.loads(r)["key"]: json.loads(r)["event"] for r in h.records}
    assert events == {
        "sudo:32747": "closed_after_typing",
        "window:612:4117": "withdrawn",
    }


def test_a_prompt_that_stays_open_needs_a_new_consent_for_each_try():
    h = Harness()
    h.g.sync([waiting_sudo_report()])
    assert h.g.grant()[0]
    assert h.g.grant()[0] is False  # already typed; waiting for the prompt to close
    h.clock += grant_core.RESULT_WAIT_SECONDS
    h.g.sync([waiting_sudo_report()])  # sudo still asks: "Sorry, try again."
    assert h.g.offers["sudo:32747"].state == "still_open"
    h.clock += 60
    h.g.sync([waiting_sudo_report()])
    assert len(h.typed_into) == 1
    for _ in range(grant_core.MAX_TRIES - 1):
        assert h.g.grant()[0]
        h.clock += grant_core.RESULT_WAIT_SECONDS
        h.g.sync([waiting_sudo_report()])
    typed, message = h.g.grant()
    assert (
        not typed
        and message == "Stopped after 3 tries on this prompt. Answer it yourself."
    )
    assert len(h.typed_into) == 3


def test_a_reopened_prompt_with_the_same_key_is_a_new_prompt():
    h = Harness()
    h.g.sync([waiting_sudo_report()])
    assert h.g.grant()[0]
    reopened = dict(waiting_sudo_report(), opened=1796529300.0)
    h.g.sync([reopened])
    assert h.g.offers["sudo:32747"].state == "waiting"
    assert len(h.typed_into) == 1


# ── focus ──


def test_refused_focus_types_nothing_and_never_reads_the_password():
    h = Harness(focus_ok=False)
    h.g.sync([waiting_sudo_report()])
    typed, message = h.g.grant()
    assert not typed
    assert (
        message
        == "Nothing typed: the terminal holding this sudo is not in front (Google Chrome is)"
    )
    assert h.secret_reads == 0 and h.typed_into == []


# ── Touch ID before typing (the captain's choice of a more secure store) ──


def test_a_grant_checks_the_focus_then_touch_id_then_the_focus_again_before_typing():
    h = Harness()
    h.g.sync([waiting_sudo_report()])
    assert h.g.grant()[0]
    assert h.calls == ["focus", "open", "focus", "type"]


def test_a_cancelled_touch_id_types_nothing_and_the_prompt_can_be_granted_again():
    h = Harness(
        secret=grant_core.SecretUnavailable(
            "Touch ID was cancelled, failed or timed out"
        )
    )
    h.g.sync([waiting_sudo_report()])
    typed, message = h.g.grant()
    assert not typed
    assert message == "Nothing typed: Touch ID was cancelled, failed or timed out."
    assert h.typed_into == [] and h.g.offers["sudo:32747"].tries == 0
    h.secret = SECRET
    assert h.g.grant()[0]
    assert h.typed_into == [("sudo:32747", SECRET)]


def test_a_focus_lost_while_touch_id_was_shown_types_nothing():
    h = Harness(focus_ok=[True, False])
    h.g.sync([waiting_sudo_report()])
    typed, message = h.g.grant()
    assert not typed
    assert (
        message
        == "Nothing typed: after Touch ID, the terminal holding this sudo is not in front (Google Chrome is)"
    )
    assert h.secret_reads == 1 and h.typed_into == []


REAL_CHAIN = [
    32747,
    32627,
    32432,
    28080,
    95501,
]  # sudo, Python, zsh, claude, Infinitary (the real reading)


def test_real_sudo_chain_reaches_its_terminal_app():
    rows = sudo_procs.parse_ps(
        (FIXTURES / "ps_sudo_waiting_2026-12-05.txt").read_text()
    )
    assert focus_rules.chain_pids(32747, rows) == REAL_CHAIN


# The captain's choice on the review (terminal targeting): type into a terminal only when
# the terminal app itself says its focused tab is on the sudo's tty, checked before every key;
# text on screen is never enough. Readings: the real WezTerm shells on this Mac and the tty
# names WezTerm's CLI printed for its panes.
WEZTERM_ROWS = sudo_procs.parse_ps(
    (FIXTURES / "ps_wezterm_shells_2026-12-05.txt").read_text()
)
WEZTERM_CHAIN = focus_rules.chain_pids(
    52121, WEZTERM_ROWS
)  # a sudo run from the shell on ttys049
# WezTerm exposes no terminal view: with a tab focused the focused element read on this Mac
# (2026-12-06) was AXRole AXWindow, subrole AXStandardWindow.
IN_WEZTERM = {
    "sudo_waiting": True,
    "sudo_tty": "ttys049",
    "chain": WEZTERM_CHAIN,
    "front_pid": 737,
    "front_name": "WezTerm",
    "front_pid_after": 737,
    "view_role": focus_rules.TERMINAL_VIEW_ROLE["com.github.wez.wezterm"],
    "focus_role": "AXWindow",
}


def test_a_sudo_in_wezterm_reaches_the_wezterm_app():
    assert WEZTERM_CHAIN == [52121, 737]


def test_terminal_not_in_front_is_refused():
    ok, reason = focus_rules.terminal_decision(
        sudo_waiting=True,
        sudo_tty="ttys099",
        chain=REAL_CHAIN,
        front_pid=737,
        front_name="WezTerm",
        has_provider=True,
        pane_tty="/dev/ttys000",
        front_pid_after=737,
        view_role="AXWindow",
        focus_role=None,
    )
    assert (
        not ok
        and reason == "the terminal holding this sudo is not in front (WezTerm is)"
    )


def test_focused_tab_must_be_on_the_sudo_tty():
    ok, reason = focus_rules.terminal_decision(
        **IN_WEZTERM, has_provider=True, pane_tty="/dev/ttys000"
    )
    assert (
        not ok
        and reason
        == "the focused WezTerm tab is on ttys000, but this sudo waits on ttys049"
    )
    ok, reason = focus_rules.terminal_decision(
        **IN_WEZTERM, has_provider=True, pane_tty="/dev/ttys049"
    )
    assert (
        ok and reason == "the focused WezTerm tab is on ttys049, where this sudo waits"
    )


def test_a_terminal_that_cannot_say_its_focused_tty_is_refused():
    # The real reading: this sudo sat under Infinitary, which has no way to say its focused tab.
    ok, reason = focus_rules.terminal_decision(
        sudo_waiting=True,
        sudo_tty="ttys099",
        chain=REAL_CHAIN,
        front_pid=95501,
        front_name="Infinitary",
        has_provider=False,
        pane_tty=None,
        front_pid_after=95501,
        view_role=None,
        focus_role=None,
    )
    assert not ok
    assert (
        reason
        == "Talon cannot read which tab is focused in Infinitary; it types only into WezTerm, Terminal or iTerm2"
    )
    ok, reason = focus_rules.terminal_decision(
        **IN_WEZTERM, has_provider=True, pane_tty=None
    )
    assert not ok and reason == "could not read which tab is focused in WezTerm"


def test_a_sudo_that_stopped_waiting_or_has_no_tty_is_refused():
    # Before every key: a sudo that timed out or was cancelled leaves a shell prompt on its tty.
    ok, reason = focus_rules.terminal_decision(
        **dict(IN_WEZTERM, sudo_waiting=False),
        has_provider=True,
        pane_tty="/dev/ttys049",
    )
    assert not ok and reason == "this sudo is no longer waiting for a password"
    ok, reason = focus_rules.terminal_decision(
        **dict(IN_WEZTERM, sudo_tty="??"), has_provider=True, pane_tty="??"
    )
    assert not ok and reason == "this sudo has no terminal to type into"


def test_the_app_in_front_must_not_change_while_the_terminal_says_its_focused_tab():
    # Review finding: the tty answer can take a moment; the keys go to whatever is in front after it.
    ok, reason = focus_rules.terminal_decision(
        **dict(IN_WEZTERM, front_pid_after=95501),
        has_provider=True,
        pane_tty="/dev/ttys049",
    )
    assert (
        not ok
        and reason
        == "another app came in front while WezTerm said which tab is focused"
    )


TERMINAL = dict(
    IN_WEZTERM,
    front_name="Terminal",
    view_role=focus_rules.TERMINAL_VIEW_ROLE["com.apple.Terminal"],
)


@pytest.mark.parametrize("role", ["AXSearchField", "AXTextField"])
def test_a_find_bar_or_text_field_with_the_focus_is_refused(role):
    # Review finding: the tab can be on the sudo's tty while its find bar takes the keys.
    ok, reason = focus_rules.terminal_decision(
        **dict(TERMINAL, focus_role=role), has_provider=True, pane_tty="/dev/ttys049"
    )
    assert (
        not ok
        and reason
        == "a find bar or text field has the focus in Terminal, not the terminal"
    )


def test_the_focus_must_be_on_the_terminal_view():
    ok, reason = focus_rules.terminal_decision(
        **dict(TERMINAL, focus_role="AXTextArea"),
        has_provider=True,
        pane_tty="/dev/ttys049",
    )
    assert ok
    ok, reason = focus_rules.terminal_decision(
        **dict(TERMINAL, focus_role="AXButton"),
        has_provider=True,
        pane_tty="/dev/ttys049",
    )
    assert not ok and reason == "the focus in Terminal is not on its terminal view"
    ok, reason = focus_rules.terminal_decision(
        **dict(TERMINAL, focus_role=None), has_provider=True, pane_tty="/dev/ttys049"
    )
    assert not ok and reason == "the focus in Terminal is not on its terminal view"


# ── the focused-tab readers (focus_live) ──
# Review finding on version 3: the code that asks the terminal which tab is focused ran in
# no test. It runs here against stand-in `wezterm` and `osascript` programs that print
# recorded answers. wezterm_list_clients_two_guis: the real client of this Mac's WezTerm
# GUI (pid 737, focused pane 0) plus a second GUI client derived from it (pid 52990,
# focused pane 3), because a real two-GUI reading would open windows on the captain's
# screen. wezterm_list_panes: the real `wezterm cli list` reading, titles and folders blanked.


def _stand_in(path, body):
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return path


@pytest.fixture
def wezterm_cli(tmp_path):
    _stand_in(
        tmp_path / "wezterm",
        'case "$*" in\n'
        + f'  "cli list-clients --format json") cat "{FIXTURES / "wezterm_list_clients_two_guis_2026-12-06.json"}" ;;\n'
        + f'  "cli list --format json") cat "{FIXTURES / "wezterm_list_panes_2026-12-06.json"}" ;;\n'
        + "  *) exit 2 ;;\n"
        + "esac\n",
    )
    return SimpleNamespace(gui=str(tmp_path / "wezterm-gui"))


def wezterm_gui(cli, pid):
    return SimpleNamespace(
        bundle="com.github.wez.wezterm", name="WezTerm", pid=pid, exe=cli.gui
    )


def test_wezterm_names_the_tab_focused_in_the_gui_in_front_not_in_another_gui(
    wezterm_cli,
):
    from trillium.sudo_grantor import focus_live

    assert focus_live._focused_tty(wezterm_gui(wezterm_cli, 737), {}) == (
        True,
        "/dev/ttys000",
    )
    assert focus_live._focused_tty(wezterm_gui(wezterm_cli, 52990), {}) == (
        True,
        "/dev/ttys046",
    )
    # A WezTerm GUI with no client in the reading cannot say which tab it shows.
    assert focus_live._focused_tty(wezterm_gui(wezterm_cli, 4242), {}) == (True, None)
    # Only the CLI installed beside the GUI in front is asked.
    elsewhere = SimpleNamespace(
        bundle="com.github.wez.wezterm",
        name="WezTerm",
        pid=737,
        exe="/nonexistent/wezterm-gui",
    )
    assert focus_live._focused_tty(elsewhere, {}) == (True, None)


@pytest.mark.parametrize(
    "bundle, script",
    [
        (
            "com.apple.Terminal",
            'tell application id "com.apple.Terminal" to get tty of selected tab of front window',
        ),
        (
            "com.googlecode.iterm2",
            'tell application id "com.googlecode.iterm2" to get tty of current session of current window',
        ),
    ],
)
def test_terminal_and_iterm2_are_asked_only_for_the_focused_tabs_tty(
    tmp_path, monkeypatch, bundle, script
):
    from trillium.sudo_grantor import focus_live

    stand_in = _stand_in(
        tmp_path / "osascript",
        f'printf \'%s\\n\' "$*" >> "{tmp_path / "argv.log"}"\n'
        + f'cat >> "{tmp_path / "stdin.log"}"\n'
        + "printf '/dev/ttys046\\n'\n",
    )
    monkeypatch.setattr(focus_live, "OSASCRIPT", str(stand_in))
    front = SimpleNamespace(
        bundle=bundle, name="Terminal", pid=900, exe="/Applications/x"
    )
    assert focus_live._focused_tty(front, {}) == (True, "/dev/ttys046")
    assert (tmp_path / "argv.log").read_text() == "-\n"  # the script goes in on stdin
    assert (tmp_path / "stdin.log").read_text() == script


def test_a_terminal_whose_applescript_fails_cannot_say_its_tab(tmp_path, monkeypatch):
    # For example when the captain has not allowed Talon to control Terminal.
    from trillium.sudo_grantor import focus_live

    stand_in = _stand_in(
        tmp_path / "osascript",
        "echo 'Not authorized to send Apple events to Terminal. (-1743)' >&2\nexit 1\n",
    )
    monkeypatch.setattr(focus_live, "OSASCRIPT", str(stand_in))
    front = SimpleNamespace(
        bundle="com.apple.Terminal", name="Terminal", pid=900, exe="/Applications/x"
    )
    assert focus_live._focused_tty(front, {}) == (True, None)


@pytest.mark.parametrize(
    "bundle", ["com.mitchellh.ghostty", "dev.warp.Warp-Stable", "com.microsoft.VSCode"]
)
def test_other_apps_have_no_tab_reader_and_run_nothing(monkeypatch, bundle):
    from trillium.sudo_grantor import focus_live

    ran = []
    monkeypatch.setattr(focus_live.subprocess, "run", lambda *a, **k: ran.append(a))
    front = SimpleNamespace(
        bundle=bundle,
        name="Other",
        pid=900,
        exe="/Applications/Other.app/Contents/MacOS/wezterm",
    )
    assert focus_live._focused_tty(front, {}) == (False, None)
    assert ran == []


class FrontApps:
    """Stand-in for talon.ui: the app in front on each read (the last one stays), and the focused element."""

    def __init__(self, fronts, role):
        self.fronts, self.role = list(fronts), role

    def active_app(self):
        return self.fronts.pop(0) if len(self.fronts) > 1 else self.fronts[0]

    def focused_element(self):
        return {"AXRole": self.role}


def recheck(monkeypatch, *, waiting, fronts, role="AXWindow"):
    from trillium.sudo_grantor import focus_live

    monkeypatch.setattr(focus_live, "ui", FrontApps(fronts, role))
    monkeypatch.setattr(sudo_procs, "waiting_sudo_pids", lambda: waiting)
    # A sudo run from the shell on ttys000 in the real WezTerm reading.
    chain = focus_rules.chain_pids(1049, WEZTERM_ROWS)
    return focus_live.terminal_recheck(
        {"kind": "terminal", "sudo_pid": 1049, "sudo_tty": "ttys000", "chain": chain}
    )


def test_the_check_before_each_key_refuses_a_sudo_that_stopped_waiting(
    monkeypatch, wezterm_cli
):
    gui = wezterm_gui(wezterm_cli, 737)
    assert recheck(monkeypatch, waiting={1049}, fronts=[gui]) == ""
    assert (
        recheck(monkeypatch, waiting=set(), fronts=[gui])
        == "this sudo is no longer waiting for a password"
    )


def test_the_check_before_each_key_reads_the_app_in_front_again_after_the_tab_answer(
    monkeypatch, wezterm_cli
):
    safari = SimpleNamespace(
        bundle="com.apple.Safari",
        name="Safari",
        pid=95501,
        exe="/Applications/Safari.app",
    )
    reason = recheck(
        monkeypatch, waiting={1049}, fronts=[wezterm_gui(wezterm_cli, 737), safari]
    )
    assert reason == "another app came in front while WezTerm said which tab is focused"


def test_the_check_before_each_key_reads_the_focused_element(monkeypatch, wezterm_cli):
    reason = recheck(
        monkeypatch,
        waiting={1049},
        fronts=[wezterm_gui(wezterm_cli, 737)],
        role="AXTextField",
    )
    assert (
        reason == "a find bar or text field has the focus in WezTerm, not the terminal"
    )


def check_with_in_front(monkeypatch, front, gui):
    """focus_live.check for the sudo on ttys000 in the real WezTerm reading, with front in front.
    Focusing the WezTerm app puts it in front."""
    from trillium.sudo_grantor import focus_live

    ui = FrontApps([front], "AXWindow")
    gui.focus = lambda: setattr(ui, "fronts", [gui])
    ui.apps = lambda background=False: [front, gui]
    monkeypatch.setattr(focus_live, "ui", ui)
    monkeypatch.setattr(focus_live.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(sudo_procs, "waiting_sudo_pids", lambda: {1049})
    monkeypatch.setattr(sudo_procs, "read_ps", lambda: WEZTERM_ROWS)
    return focus_live.check({"kind": "terminal_sudo", "pid": 1049, "tty": "ttys000"})


def test_after_the_touch_id_window_the_sudos_terminal_comes_back_in_front(
    monkeypatch, wezterm_cli
):
    from trillium.sudo_grantor import focus_live

    gui = wezterm_gui(wezterm_cli, 737)
    touch_id = SimpleNamespace(
        bundle=focus_live.TOUCH_ID_BUNDLE, name="coreautha", pid=640, exe=""
    )
    result = check_with_in_front(monkeypatch, touch_id, gui)
    assert result.ok and result.target["app"] is gui


def test_an_app_the_captain_moved_to_is_not_left_for_the_terminal(
    monkeypatch, wezterm_cli
):
    safari = SimpleNamespace(
        bundle="com.apple.Safari",
        name="Safari",
        pid=95501,
        exe="/Applications/Safari.app",
    )
    result = check_with_in_front(monkeypatch, safari, wezterm_gui(wezterm_cli, 737))
    assert (
        not result.ok
        and result.reason
        == "the terminal holding this sudo is not in front (Safari is)"
    )


class TerminalTyping:
    """Runs typist._type_terminal with the focus recheck scripted and key presses recorded."""

    def __init__(self, monkeypatch, stop_at_check=None):
        from trillium.sudo_grantor import focus_live, typist

        self.typist = typist
        self.events = []
        self.checks = 0

        def recheck(target):
            self.checks += 1
            self.events.append("check")
            if stop_at_check is not None and self.checks >= stop_at_check:
                return "the focused WezTerm tab is on ttys000, but this sudo waits on ttys049"
            return ""

        class Keys:
            @staticmethod
            def key_press(key, **mods):
                self.events.append(
                    "clear"
                    if (key, mods.get("ctrl")) == ("u", True)
                    else f"other:{key}"
                )

        monkeypatch.setattr(focus_live, "terminal_recheck", recheck)
        monkeypatch.setattr(typist, "ctrl", Keys)
        monkeypatch.setattr(typist, "_press", lambda ch, app: self.events.append("key"))
        monkeypatch.setattr(
            typist, "_press_return", lambda app: self.events.append("return")
        )
        monkeypatch.setattr(typist, "KEY_GAP_SECONDS", 0)

    def run(self, secret):
        return self.typist._type_terminal(
            secret, {"kind": "terminal", "sudo_pid": 52121}, None
        )


def test_terminal_typing_rechecks_the_tty_before_every_key_and_before_return(
    monkeypatch,
):
    t = TerminalTyping(monkeypatch)
    result = t.run(SECRET)
    assert result.returned and not result.stopped
    assert t.events == ["check", "clear"] + ["check", "key"] * len(SECRET) + [
        "check",
        "return",
    ]


def test_terminal_typing_stops_without_return_when_the_tty_check_fails_mid_password(
    monkeypatch,
):
    t = TerminalTyping(
        monkeypatch, stop_at_check=6
    )  # the focused tab changes after four characters
    result = t.run(SECRET)
    assert not result.returned
    assert (
        result.stopped
        == "while typing, the focused WezTerm tab is on ttys000, but this sudo waits on ttys049"
    )
    assert t.events == ["check", "clear"] + ["check", "key"] * 4 + ["check"]


# ── a password window gets Return only when its field holds exactly the password ──
# Approved admin-window adverse case: a prompt that ignores the keys gets no Return.
# Review finding: an unreadable or partial count must not lead to Return either.


def test_password_window_field_must_start_empty():
    assert grant_core.field_check(0, 0) == ""
    assert (
        grant_core.field_check(None, 0)
        == "the password field's character count cannot be read"
    )
    assert (
        grant_core.field_check(3, 0)
        == "the password field could not be emptied before typing"
    )


def test_password_window_field_must_hold_exactly_the_typed_characters():
    n = len(SECRET)
    assert grant_core.field_check(n, n) == ""
    assert (
        grant_core.field_check(None, n)
        == "the password field's character count cannot be read"
    )
    assert (
        grant_core.field_check(n - 1, n)
        == "the password field does not hold exactly the typed characters"
    )
    assert (
        grant_core.field_check(n + 1, n)
        == "the password field does not hold exactly the typed characters"
    )


# ── no secret in records ──


@pytest.mark.parametrize(
    "harness",
    [
        Harness(),
        Harness(type_error=RuntimeError(f"bad key {SECRET}")),
        Harness(typed=grant_core.TypeResult(received=False, returned=False)),
        Harness(
            typed=grant_core.TypeResult(
                stopped="the focus moved to another app while typing"
            )
        ),
    ],
    ids=["typed", "typing raised", "field ignored the keys", "focus moved"],
)
def test_records_and_messages_never_carry_the_password(harness, capsys):
    h = harness
    h.g.sync([waiting_sudo_report(), admin_prompt_report()])
    _, message = h.g.grant("window:612:4117")
    h.clock += grant_core.RESULT_WAIT_SECONDS
    h.g.sync([waiting_sudo_report()])
    out = capsys.readouterr()
    for text in [message, out.out, out.err, *h.records]:
        assert SECRET not in text
        assert "c0rrect" not in text


def test_typing_that_raises_reports_a_failure_without_details():
    h = Harness(type_error=RuntimeError(f"bad key {SECRET}"))
    h.g.sync([waiting_sudo_report()])
    typed, message = h.g.grant()
    assert not typed
    assert (
        message
        == "Typing failed. Details are withheld because they could hold the password."
    )


def test_a_field_that_received_nothing_is_not_submitted():
    h = Harness(typed=grant_core.TypeResult(received=False, returned=False))
    h.g.sync([admin_prompt_report()])
    typed, message = h.g.grant()
    assert not typed
    assert (
        message
        == "The prompt's password field received no characters, so Return was not pressed."
    )
    assert h.g.offers["window:612:4117"].state == "ignored"


FORBIDDEN = [
    r"actions\.insert\(",
    r"actions\.key\(",
    r"actions\.user\.paste",
    r"actions\.auto_insert",
    r"clip\.",
    r"\bsecurity\b.*add-generic-password",
    r"\bsecurity\b.*find-generic-password",
]


def test_the_password_never_goes_through_actions_the_clipboard_or_a_command_line():
    sources = sorted(PKG.glob("*.py"))
    assert sources
    hits = [
        f"{p.name}: {pat}"
        for p in sources
        for pat in FORBIDDEN
        if re.search(pat, p.read_text())
    ]
    assert hits == []


# ── the password store: sealed by the Secure Enclave (se_store, se_helper.swift) ──

GRANT_REASON = "type your saved password into the prompt you granted"
GATED = (
    4,
    "gated: the key works only after the captain's Touch ID, Apple Watch or password",
)
NOT_GATED = (1, "not gated: the saved key worked without the captain")
NOT_APPROVED = (2, "not approved: Touch ID was cancelled, failed or timed out")


def helper_stand_in(python_tool, tmp_path, gated=GATED, load=(0, ""), load_seconds=0):
    """A stand-in for the built se_helper: it logs each call's arguments and stdin, keeps
    the password as plain text where the real one seals it, and answers as told."""
    log = tmp_path / "helper_calls.jsonl"
    exe = python_tool(
        tmp_path / "helper",
        "import json, sys, time\n"
        + "mode, path = sys.argv[1], sys.argv[2]\n"
        + "data = sys.stdin.read() if mode == 'save' else None\n"
        + f"with open({str(log)!r}, 'a') as f:\n"
        + "    f.write(json.dumps({'argv': sys.argv[1:], 'stdin': data}) + '\\n')\n"
        + "if mode == 'save':\n"
        + "    open(path, 'w').write(data)\n"
        + "    sys.exit(0)\n"
        + f"code, err = {gated!r} if mode == 'gated' else {load!r}\n"
        + f"time.sleep({load_seconds} if mode == 'load' else 0)\n"
        + "if code == 0:\n"
        + "    sys.stdout.write(open(path).read())\n"
        + "sys.stderr.write(err)\n"
        + "sys.exit(code)\n",
    )
    return exe, log


def helper_calls(log):
    return (
        [json.loads(line) for line in log.read_text().splitlines()]
        if log.exists()
        else []
    )


def test_the_password_reaches_the_helper_only_on_stdin_and_comes_back_only_on_stdout(
    tmp_path, python_tool
):
    exe, log = helper_stand_in(python_tool, tmp_path)
    sealed = str(tmp_path / "talon-sudo-grantor" / "password.sealed")
    se_store.save(SECRET, sealed, exe)
    assert se_store.load(GRANT_REASON, sealed, exe) == SECRET
    calls = helper_calls(log)
    assert [c["argv"] for c in calls] == [
        ["save", sealed],
        ["gated", sealed],
        ["load", sealed, GRANT_REASON],
    ]
    assert calls[0]["stdin"] == SECRET
    assert all(SECRET not in arg for c in calls for arg in c["argv"])
    assert os.stat(tmp_path / "talon-sudo-grantor").st_mode & 0o777 == 0o700


@pytest.mark.parametrize(
    "gate",
    [NOT_GATED, (1, "the gate check failed: the Secure Enclave is busy")],
    ids=["not gated", "gate check failed"],
)
def test_a_password_the_secure_enclave_does_not_guard_is_not_kept(
    tmp_path, python_tool, gate
):
    exe, _ = helper_stand_in(python_tool, tmp_path, gated=gate)
    sealed = tmp_path / "password.sealed"
    with pytest.raises(se_store.StoreError) as raised:
        se_store.save(SECRET, str(sealed), exe)
    assert not sealed.exists()
    assert SECRET not in str(raised.value)


@pytest.mark.parametrize(
    "load, seconds, timeout",
    [(NOT_APPROVED, 0, 30), ((0, ""), 3, 0.5)],
    ids=["Touch ID cancelled", "Touch ID not answered"],
)
def test_touch_id_refused_or_unanswered_opens_nothing(
    tmp_path, python_tool, load, seconds, timeout
):
    exe, _ = helper_stand_in(python_tool, tmp_path, load=load, load_seconds=seconds)
    sealed = tmp_path / "password.sealed"
    sealed.write_text(SECRET)
    with pytest.raises(se_store.NotApproved) as raised:
        se_store.load(GRANT_REASON, str(sealed), exe, timeout=timeout)
    assert SECRET not in str(raised.value)


def test_no_saved_password_starts_no_helper(tmp_path, python_tool):
    exe, log = helper_stand_in(python_tool, tmp_path)
    assert se_store.load(GRANT_REASON, str(tmp_path / "password.sealed"), exe) is None
    assert helper_calls(log) == []


ON_A_MAC = sys.platform == "darwin" and Path(se_store.SWIFTC).exists()

# macOS refuses to make a Secure Enclave key (errSecInteractionNotAllowed,
# -25308) for a process outside the signed-in desktop session, such as an SSH
# shell or a background agent. That refusal says nothing about the helper, so
# these two tests skip there instead of failing.
SESSION_REFUSED = ("could not seal the password", "Code=-25308")


def skip_if_session_refused(err):
    if all(part in str(err) for part in SESSION_REFUSED):
        pytest.skip(
            "this process may not make Secure Enclave keys (no desktop session)"
        )


@pytest.mark.skipif(not ON_A_MAC, reason="needs macOS with swiftc and a Secure Enclave")
def test_the_real_helper_keeps_the_password_only_sealed_and_gated(tmp_path):
    # Runs the real Secure Enclave; never opens the password, which would ask for Touch ID.
    store = tmp_path / "talon-sudo-grantor"
    exe = se_store.helper(store_dir=str(store))
    sealed = store / "password.sealed"
    try:
        se_store.save(
            SECRET, str(sealed), exe
        )  # raises unless the key then refuses to work without the captain
    except se_store.StoreError as e:
        skip_if_session_refused(e)
        raise
    assert SECRET.encode() not in sealed.read_bytes()
    assert sealed.stat().st_mode & 0o777 == 0o600
    assert se_store.gated(str(sealed), exe) is True


@pytest.mark.skipif(not ON_A_MAC, reason="needs macOS with swiftc and a Secure Enclave")
def test_the_gate_check_catches_a_key_made_without_the_touch_id_rule(tmp_path):
    rule = "[.privateKeyUsage, .userPresence]"
    text = Path(se_store.HELPER_SOURCE).read_text()
    assert text.count(rule) == 1
    unguarded = tmp_path / "se_helper_without_touch_id.swift"
    unguarded.write_text(text.replace(rule, "[.privateKeyUsage]"))
    exe = se_store.helper(str(unguarded), str(tmp_path / "store"))
    sealed = tmp_path / "store" / "password.sealed"
    with pytest.raises(se_store.StoreError) as raised:
        se_store.save(SECRET, str(sealed), exe)
    skip_if_session_refused(raised.value)
    assert "opened without Touch ID" in str(raised.value)
    assert not sealed.exists()


# ── Touch ID ──


def test_a_touch_id_prompt_gets_no_grant():
    h = Harness()
    h.g.sync([touch_id_report()])
    offer = h.g.offers["window:640:4120"]
    assert not offer.grantable
    typed, message = h.g.grant()
    assert not typed and message == "Only your finger can answer this prompt."
    assert h.focus_calls == [] and h.secret_reads == 0


# ── the detector names each prompt by key ──


def test_detector_reports_carry_the_key_the_grantor_finds_them_by(
    monkeypatch, tmp_path
):
    from trillium.sudo_prompt import sudo_prompt

    monkeypatch.setattr(
        sudo_prompt, "REPORT_PATH", str(tmp_path / "sudo_prompts.jsonl")
    )
    monkeypatch.setattr(sudo_prompt, "_open", {})
    rep = admin_prompt_report()
    del rep["key"]
    sudo_prompt._open_prompt("window:612:4117", rep)
    assert [r["key"] for r in sudo_prompt.Actions.sudo_prompts_open()] == [
        "window:612:4117"
    ]
