"""Sudo and keychain prompt detector (trillium/sudo_prompt).

Intent, from the captain's approved plan: the detector reads each sudo or
keychain prompt on this Mac and reports which prompt it is, what program asked
and what it asks for, and it never fills in or clicks anything.

Fixtures are real readings from this Mac (macOS 26.3, 2026-12-05):
- ps_sudo_waiting_2026-12-05.txt: the process table while `sudo -k -v` waited at "Password:".
- authd_tailscale_prompt_2026-12-05.ndjson: authd's log for a real Tailscale update
  prompt that stayed open from 12:24 to 13:15.
- authd_mdmclient_2026-12-05.ndjson: authd's log for two requests granted with no prompt.
- apple_prompt_wording_macos26.3.json: Apple's prompt wording from SecurityAgent and coreautha.
- ps_sudo_job_states_2026-12-06.txt: `sudo -k -v` at "Password:" running in the foreground,
  stopped, stopped behind a shell that kept the terminal, and in the background; and a
  running background process beside a foreground one.
The live check that the running detector reads a real prompt is
.tests/lab/sudo_prompt_live_check.py.
"""

import json
import re
from pathlib import Path

import pytest

from trillium.sudo_prompt import authd_log, prompt_text, sudo_procs

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).parent / "fixtures" / "sudo_prompt"
PKG = ROOT / "trillium" / "sudo_prompt"


def wording():
    return json.loads((FIXTURES / "apple_prompt_wording_macos26.3.json").read_text())


def authd_events(name):
    with open(FIXTURES / name) as f:
        return authd_log.parse_ndjson(f)


# ── terminal sudo ──


def job_readings():
    """The fixture's readings by number: "1" -> its ps lines."""
    out, name = {}, None
    for line in (
        (FIXTURES / "ps_sudo_job_states_2026-12-06.txt").read_text().splitlines()
    ):
        if line.startswith("## "):
            name = line.split()[1]
            out[name] = ""
        elif name and not line.startswith("#"):
            out[name] += line + "\n"
    return out


# Review finding (stopped sudo): a sudo suspended with Ctrl-Z or left in the background has
# no children and its tty, yet it reads nothing; the shell owns the terminal. Only a running
# sudo in its terminal's foreground group waits for a password.
@pytest.mark.parametrize(
    "reading, pid, waits",
    [("1", 61935, True), ("2", 61935, False), ("3", 64924, False), ("4", 68304, False)],
)
def test_only_a_running_sudo_in_its_terminals_foreground_waits_for_a_password(
    monkeypatch, reading, pid, waits
):
    monkeypatch.setattr(sudo_procs, "sudo_pids", lambda: [pid])
    monkeypatch.setattr(sudo_procs, "child_count", lambda p: 0)
    monkeypatch.setattr(
        sudo_procs, "read_job_states", lambda pids: job_readings()[reading]
    )
    assert sudo_procs.waiting_sudo_pids() == ({pid} if waits else set())


def test_a_running_process_outside_its_terminals_foreground_reads_nothing_from_it():
    # The same finding: running is not enough; its process group must own the terminal.
    states = sudo_procs.parse_job_states(job_readings()["5"])
    assert sudo_procs.at_prompt(*states[74897])  # the foreground sleep
    assert not sudo_procs.at_prompt(*states[74903])  # the background sleep, running


def test_reads_the_real_waiting_sudo_from_this_mac():
    rows = sudo_procs.parse_ps(
        (FIXTURES / "ps_sudo_waiting_2026-12-05.txt").read_text()
    )
    rep = sudo_procs.describe_waiting_sudo(32747, rows)
    assert rep["kind"] == "terminal_sudo"
    assert rep["label"] == "Terminal sudo"
    assert rep["command"] == "sudo -k -v"
    assert rep["asks_for"] == "a refresh of your sudo sign-in (sudo -v)"
    assert rep["tty"] == "ttys099"
    assert rep["asker"] == "Python"
    assert rep["program_pid"] == 32627
    assert rep["chain"] == ["Python", "zsh", "claude", "Infinitary"]
    assert rep["terminal_app"] == "Infinitary"


def test_sudo_command_lines_say_what_root_is_asked_for():
    # The first is the NOPASSWD command in this Mac's sudoers; the rest are common forms.
    assert (
        sudo_procs.describe_sudo_args("sudo /usr/bin/pmset -a disablesleep 1")
        == "root to run: /usr/bin/pmset -a disablesleep 1"
    )
    assert (
        sudo_procs.describe_sudo_args("sudo -u postgres psql")
        == "postgres to run: psql"
    )
    assert (
        sudo_procs.describe_sudo_args("sudo -k -- ls /var/root")
        == "root to run: ls /var/root"
    )
    assert (
        sudo_procs.describe_sudo_args("sudo -l")
        == "a list of your sudo rights (sudo -l)"
    )
    assert sudo_procs.describe_sudo_args("sudo -i") == "a root shell"


# ── admin prompts: authd's log ──


def test_names_the_open_tailscale_prompt_while_it_waits():
    events = [
        e
        for e in authd_events("authd_tailscale_prompt_2026-12-05.ndjson")
        if e[0] < "2026-12-05 13:00"
    ]
    open_now = authd_log.open_prompts(events)
    assert [r["engine"] for r in open_now] == [957]
    assert open_now[0]["prompted"] == "2026-12-05 12:24:32.972241-0800"


def test_names_program_pid_and_right_once_the_tailscale_prompt_closes():
    events = authd_events("authd_tailscale_prompt_2026-12-05.ndjson")
    assert authd_log.open_prompts(events) == []
    req = authd_log.requests(events)[957]
    assert req["client"] == (
        "/Applications/Tailscale.app/Contents/Frameworks/Sparkle.framework/Versions/B/XPCServices/Installer.xpc"
    )
    assert req["pid"] == 97654
    assert req["rights"] == ["io.tailscale.ipn.macsys.sparkle2-auth"]
    assert req["outcome"] == "Succeeded authorizing"


def test_reads_program_and_right_from_the_request_line():
    # Only the request line, as the log stands before authd answers it.
    first = [
        e
        for e in authd_events("authd_mdmclient_2026-12-05.ndjson")
        if e[0] < "2026-12-05 18:02:47.691"
    ]
    assert len(first) == 1
    reqs = authd_log.requests(first)
    assert reqs[1073]["client"] == "/usr/libexec/mdmclient"
    assert reqs[1073]["pid"] == 97302
    assert reqs[1073]["rights"] == ["com.apple.ServiceManagement.daemons.modify"]
    assert reqs[1073]["started"] == "2026-12-05 18:02:47.690346-0800"
    # granted to a root process with no prompt, so nothing is open
    assert (
        authd_log.open_prompts(authd_events("authd_mdmclient_2026-12-05.ndjson")) == []
    )


# ── Apple's prompt windows ──


def _fill(template, values):
    out = template
    for i, v in enumerate(values, 1):
        out = out.replace(f"%{i}$@", v)
    for v in values:
        out = out.replace("%@", v, 1)
    return out


def test_every_apple_prompt_headline_is_named():
    w = wording()
    headlines = [
        t
        for t in w["securityagent"]
        if re.search(
            r"wants to|has been updated|may have been updated|An application named|to make changes to",
            t,
        )
    ]
    headlines += [
        w["coreautha"]["APP_ASKING_AUTH"],
        w["coreautha"]["APP_ASKING_AUTH_NO_REASON"],
    ]
    assert (
        len(headlines) == 26
    )  # 24 SecurityAgent headlines in the fixture, 2 coreautha
    unnamed = []
    for template in headlines:
        line = _fill(template, ["Tailscale", "login"])
        hit = prompt_text.match_headline(line)
        if hit is None:
            unnamed.append(template)
        elif "group" not in template:
            assert hit[1] == "Tailscale", template
    assert unnamed == []


def test_reads_an_admin_prompt_window():
    w = wording()
    rep = prompt_text.read_prompt(
        [
            _fill("%1$@ wants to make changes.", ["Tailscale"]),
            "Touch ID or enter your password to allow this.",
        ],
        ["Use Password…", "Cancel"],
        "com.apple.SecurityAgent",
    )
    assert "Touch ID or enter your password to allow this." in w["securityagent"]
    assert rep["kind"] == "admin_change"
    assert rep["label"] == "Admin change"
    assert rep["asker"] == "Tailscale"
    assert rep["asks_for"] == "admin rights to make changes"
    assert rep["answer_with"] == "Touch ID or enter your password to allow this."
    assert rep["buttons"] == ["Use Password…", "Cancel"]
    assert rep["source"] == "SecurityAgent"


def test_reads_a_keychain_item_window():
    w = wording()
    buttons = w["securityagent_windows"]["ConfirmAccess"]
    assert {"Always Allow", "Deny", "Allow"} <= set(buttons)
    rep = prompt_text.read_prompt(
        [
            _fill(
                "%1$@ wants to use your confidential information stored in “%2$@” in your keychain.",
                ["Google Chrome", "Chrome Safe Storage"],
            ),
            _fill("To allow this, enter the “%1$@” keychain password.", ["login"]),
        ],
        ["Always Allow", "Deny", "Allow"],
        "com.apple.SecurityAgent",
    )
    assert rep["kind"] == "keychain_item"
    assert rep["asker"] == "Google Chrome"
    assert rep["asks_for"] == "use the keychain item “Chrome Safe Storage”"
    assert rep["answer_with"] == 'To allow this, enter the "login" keychain password.'


def test_reads_a_keychain_key_window():
    rep = prompt_text.read_prompt(
        [
            _fill(
                "%1$@ wants to sign using key “%2$@” in your keychain.",
                ["codesign", "privateKey"],
            )
        ],
        ["Always Allow", "Deny", "Allow"],
        "com.apple.SecurityAgent",
    )
    assert rep["kind"] == "keychain_key"
    assert rep["asker"] == "codesign"
    assert rep["asks_for"] == "sign using the key “privateKey”"


def test_reads_a_touch_id_window():
    w = wording()["coreautha"]
    rep = prompt_text.read_prompt(
        [
            _fill(w["APP_ASKING_AUTH"], ["sudo", "authenticate as an administrator"]),
            w["TOUCH_ID_AUTH"],
        ],
        [w["CANCEL"]],
        "com.apple.LocalAuthentication.UIAgent",
    )
    assert rep["kind"] == "touch_id"
    assert rep["asker"] == "sudo"
    assert rep["asks_for"] == "authenticate as an administrator"
    assert rep["answer_with"] == "Touch ID to allow this."


def test_an_unrecognized_securityagent_window_is_still_reported():
    rep = prompt_text.read_prompt(
        ["Sorry, you attempted to authenticate too many times."],
        ["OK"],
        "com.apple.SecurityAgent",
    )
    assert rep["kind"] == "unknown"
    assert rep["headline"] == "Sorry, you attempted to authenticate too many times."


def test_another_apps_window_is_not_a_prompt():
    assert (
        prompt_text.read_prompt(
            ["Tailscale wants to update"], ["Install"], "io.tailscale.ipn.macsys"
        )
        is None
    )


# ── read only ──

FORBIDDEN = [
    r"\.perform\(",
    r"AXPress",
    r"mouse_click",
    r"ctrl\.mouse",
    r"ctrl\.key_press",
    r"actions\.key\(",
    r"actions\.insert\(",
    r"actions\.user\.paste",
    r"actions\.edit\.",
    r"clip\.set",
    r"\.write\(fd",
    r"os\.write\(",
    r"set_attr",
    r"\[\s*[\"']AXValue[\"']\s*\]\s*=",
]


def test_detector_never_types_clicks_or_fills():
    sources = sorted(PKG.glob("*.py"))
    assert [p.name for p in sources] == [
        "authd_log.py",
        "prompt_text.py",
        "sudo_procs.py",
        "sudo_prompt.py",
    ]
    hits = [
        f"{p.name}: {pat}"
        for p in sources
        for pat in FORBIDDEN
        if re.search(pat, p.read_text())
    ]
    assert hits == []
