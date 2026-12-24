"""Forwarding the voice activity tail to the fleet OpenTelemetry listener.

Intent, from the ask: forward every voice tail event as OTLP JSON log records with host.name
and voice.* attributes, hold events while the listener is unreachable, keep the local tail as
the source, and never print the bearer token. A loopback stand-in collector plays the listener.
"""

import fcntl
import json
import os
import socket
import subprocess
import sys
import threading
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from trillium.voice_activity import forward, forward_proc, tail

TOKEN = "sentinel-token-7f3a91c2"
DAY = date(2026, 12, 22)
# A real Mac's lines from the tail: ts, mac, kind, origin, then counts only.
COMMAND = {
    "ts": "2026-12-22T20:41:03.512-08:00",
    "mac": "macbook",
    "kind": "command",
    "origin": "mic",
    "words": 4,
    "commands": 1,
    "ms": 1840,
    "mode": "command",
}
SOUND = {
    "ts": "2026-12-22T20:41:09.100-08:00",
    "mac": "macbook",
    "kind": "sound",
    "origin": "mic",
    "sound": "tongue_click",
    "did": "repeat",
}
BUTTON = {
    "ts": "2026-12-22T20:41:11.250-08:00",
    "mac": "macbook",
    "kind": "button",
    "origin": "key",
    "key": "f19",
    "watched": False,
}


class Collector:
    """Records each request; `status` is what it answers, `echo` puts the bearer in the reply."""

    def __init__(self):
        self.requests = []
        self.status = 200
        self.reject_lines_with = None
        self.echo = False
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                auth = self.headers.get("Authorization")
                status = owner.status
                records = [
                    r
                    for rl in body["resourceLogs"]
                    for sl in rl["scopeLogs"]
                    for r in sl["logRecords"]
                ]
                needle = owner.reject_lines_with
                if (
                    status == 200
                    and needle
                    and any(needle in json.dumps(r) for r in records)
                ):
                    status = 400
                owner.requests.append(
                    {"path": self.path, "auth": auth, "body": body, "status": status}
                )
                reply = (auth or "").encode() if owner.echo else b"{}"
                self.send_response(status)
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/v1/logs"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def accepted(self):
        return [r for r in self.requests if r["status"] == 200]

    def records(self):
        return [
            r
            for req in self.accepted()
            for rl in req["body"]["resourceLogs"]
            for sl in rl["scopeLogs"]
            for r in sl["logRecords"]
        ]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def collector():
    found = Collector()
    yield found
    found.close()


@pytest.fixture
def token_file(tmp_path):
    path = tmp_path / "sender.token"
    path.write_text(TOKEN + "\n")
    return path


def closed_port_url():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{sock.getsockname()[1]}/v1/logs"


def append(directory, *lines):
    for line in lines:
        tail.append(directory, line)


def attrs(record):
    return {a["key"]: next(iter(a["value"].values())) for a in record["attributes"]}


def cycle(directory, url, today=DAY):
    return forward.forward_once(
        directory, directory / forward.STATE_NAME, url, TOKEN, today
    )


def test_a_command_becomes_an_otlp_record_with_host_name_and_voice_attributes(
    voice_tail, collector
):
    append(voice_tail, COMMAND)
    assert cycle(voice_tail, collector.url) == (1, forward.SENT)

    request = collector.accepted()[0]
    assert request["path"] == "/v1/logs"
    assert request["auth"] == f"Bearer {TOKEN}"
    [resource] = request["body"]["resourceLogs"]
    assert {a["key"]: a["value"] for a in resource["resource"]["attributes"]}[
        "host.name"
    ] == {"stringValue": "macbook"}
    [record] = collector.records()
    assert record["timeUnixNano"] == "1798000863512000000"  # 2026-12-23T04:41:03.512Z
    assert record["body"] == {"stringValue": "voice.command"}
    assert record["attributes"] == [
        {"key": "voice.kind", "value": {"stringValue": "command"}},
        {"key": "voice.origin", "value": {"stringValue": "mic"}},
        {"key": "voice.words", "value": {"intValue": "4"}},
        {"key": "voice.commands", "value": {"intValue": "1"}},
        {"key": "voice.ms", "value": {"intValue": "1840"}},
        {"key": "voice.mode", "value": {"stringValue": "command"}},
    ]


def test_every_kind_is_forwarded_and_events_are_grouped_by_the_mac_that_spoke(
    voice_tail, collector
):
    other = {**SOUND, "mac": "mini0"}
    append(voice_tail, COMMAND, SOUND, BUTTON, other)
    cycle(voice_tail, collector.url)

    resources = collector.accepted()[0]["body"]["resourceLogs"]
    hosts = {
        r["resource"]["attributes"][0]["value"]["stringValue"]: len(
            r["scopeLogs"][0]["logRecords"]
        )
        for r in resources
    }
    assert hosts == {"macbook": 3, "mini0": 1}
    kinds = sorted(attrs(r)["voice.kind"] for r in collector.records())
    assert kinds == ["button", "command", "sound", "sound"]
    button = next(r for r in collector.records() if attrs(r)["voice.kind"] == "button")
    assert attrs(button)["voice.watched"] is False


def test_text_in_a_line_is_never_forwarded(voice_tail, collector):
    # The tail drops unknown fields on write; a hand-edited line must not get past here either.
    path = tail.day_file(voice_tail, datetime.fromisoformat(COMMAND["ts"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({**COMMAND, "text": "open the secret plan"}) + "\n")
    cycle(voice_tail, collector.url)
    assert "secret plan" not in json.dumps(collector.requests)


def test_the_next_pass_sends_only_new_events_and_the_day_file_is_untouched(
    voice_tail, collector
):
    append(voice_tail, COMMAND)
    day_file = tail.day_file(voice_tail, datetime.fromisoformat(COMMAND["ts"]))
    before = day_file.read_bytes()
    cycle(voice_tail, collector.url)
    assert cycle(voice_tail, collector.url) == (0, forward.SENT)

    append(voice_tail, SOUND)
    assert cycle(voice_tail, collector.url) == (1, forward.SENT)

    assert [attrs(r)["voice.kind"] for r in collector.records()] == ["command", "sound"]
    assert day_file.read_bytes().startswith(before)


def test_events_wait_while_the_listener_is_down_and_arrive_once_in_order_after(
    voice_tail, collector
):
    append(voice_tail, COMMAND, SOUND)
    assert cycle(voice_tail, closed_port_url()) == (0, forward.HELD)
    state = json.loads((voice_tail / forward.STATE_NAME).read_text())
    assert state == {"days": {"2026-12-22": 0}}

    append(voice_tail, BUTTON)
    assert cycle(voice_tail, collector.url) == (3, forward.SENT)
    assert [attrs(r)["voice.kind"] for r in collector.records()] == [
        "command",
        "sound",
        "button",
    ]
    assert cycle(voice_tail, collector.url) == (0, forward.SENT)
    assert len(collector.records()) == 3


@pytest.mark.parametrize("status", [401, 403, 429, 500, 503])
def test_events_wait_when_the_listener_answers_with_a_status_that_may_clear(
    voice_tail, collector, status
):
    collector.status = status
    append(voice_tail, COMMAND)
    assert cycle(voice_tail, collector.url) == (0, forward.HELD)
    collector.status = 200
    assert cycle(voice_tail, collector.url) == (1, forward.SENT)


def test_one_line_the_listener_refuses_does_not_block_the_ones_behind_it(
    voice_tail, collector
):
    collector.reject_lines_with = "tongue_click"
    append(voice_tail, COMMAND, SOUND, BUTTON)
    assert cycle(voice_tail, collector.url)[1] == forward.SENT
    assert [attrs(r)["voice.kind"] for r in collector.records()] == [
        "command",
        "button",
    ]
    assert cycle(voice_tail, collector.url) == (0, forward.SENT)


def test_a_line_still_being_written_waits_for_its_newline(voice_tail, collector):
    path = tail.day_file(voice_tail, datetime.fromisoformat(COMMAND["ts"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    whole = json.dumps(COMMAND, separators=(",", ":"))
    path.write_text(whole + "\n" + whole[:30])
    assert cycle(voice_tail, collector.url) == (1, forward.SENT)
    with open(path, "a") as handle:
        handle.write(whole[30:] + "\n")
    assert cycle(voice_tail, collector.url) == (1, forward.SENT)
    assert len(collector.records()) == 2


def test_yesterdays_unsent_events_go_before_todays_when_the_day_changes(
    voice_tail, collector
):
    late = {**COMMAND, "ts": "2026-12-22T23:59:58.000-08:00"}
    early = {**SOUND, "ts": "2026-12-23T00:00:02.000-08:00"}
    append(voice_tail, late)
    cycle(voice_tail, closed_port_url())
    append(voice_tail, early)
    assert cycle(voice_tail, collector.url, today=date(2026, 12, 23)) == (
        2,
        forward.SENT,
    )
    assert [attrs(r)["voice.kind"] for r in collector.records()] == ["command", "sound"]
    state = json.loads((voice_tail / forward.STATE_NAME).read_text())
    assert sorted(state["days"]) == ["2026-12-22", "2026-12-23"]


def test_a_line_that_lands_late_in_an_earlier_days_file_is_still_sent(
    voice_tail, collector
):
    # A Handy take read just after midnight is written at the take's own time, in yesterday's file.
    append(voice_tail, COMMAND)
    cycle(voice_tail, collector.url)
    next_day = date(2026, 12, 23)
    cycle(voice_tail, collector.url, today=next_day)
    late_take = {**COMMAND, "ts": "2026-12-22T23:59:50.000-08:00", "kind": "dictation"}
    late_take.update(origin="handy", source="handy", words=21, ms=9000)
    append(voice_tail, late_take)

    assert cycle(voice_tail, collector.url, today=next_day) == (1, forward.SENT)
    assert [attrs(r)["voice.kind"] for r in collector.records()] == [
        "command",
        "dictation",
    ]


def test_a_first_run_sends_today_and_not_the_history_of_earlier_days(
    voice_tail, collector
):
    append(voice_tail, COMMAND)  # 2026-12-22, before the run's today
    append(voice_tail, {**SOUND, "ts": "2026-12-23T08:00:00.000-08:00"})
    assert cycle(voice_tail, collector.url, today=date(2026, 12, 23)) == (
        1,
        forward.SENT,
    )
    assert [attrs(r)["voice.kind"] for r in collector.records()] == ["sound"]


def test_a_file_dated_ahead_of_the_macs_date_is_sent(voice_tail, collector):
    # After a move west the date can run behind a file already written.
    append(voice_tail, {**SOUND, "ts": "2026-12-23T01:00:00.000-08:00"})
    assert cycle(voice_tail, collector.url, today=date(2026, 12, 22)) == (
        1,
        forward.SENT,
    )


def test_a_large_backlog_goes_in_batches_and_loses_nothing(voice_tail, collector):
    for index in range(forward.BATCH_LINES + 5):
        append(
            voice_tail,
            {
                **SOUND,
                "ts": f"2026-12-22T20:{index // 60:02d}:{index % 60:02d}.000-08:00",
            },
        )
    assert cycle(voice_tail, collector.url) == (forward.BATCH_LINES + 5, forward.SENT)
    assert len(collector.accepted()) == 2
    assert len(collector.records()) == forward.BATCH_LINES + 5


# ── token privacy ──


def run_child(voice_tail, url, token_file, *extra):
    return subprocess.run(
        [
            sys.executable,
            str(forward_proc.SCRIPT),
            "--once",
            "--dir",
            str(voice_tail),
            "--url",
            url,
            "--token-file",
            str(token_file),
            *extra,
        ],
        capture_output=True,
        text=True,
        timeout=30,
        cwd="/",
    )


def test_the_child_delivers_a_tail_and_never_prints_the_token(
    voice_tail, collector, token_file
):
    # A real subprocess: entry point by path, as Talon starts it.
    today = datetime.now().astimezone()
    append(voice_tail, {**COMMAND, "ts": today.isoformat(timespec="milliseconds")})
    collector.echo = True
    done = run_child(voice_tail, collector.url, token_file)
    assert done.returncode == 0
    assert len(collector.records()) == 1
    assert collector.accepted()[0]["auth"] == f"Bearer {TOKEN}"
    assert TOKEN not in done.stdout + done.stderr
    assert TOKEN not in (voice_tail / forward.STATE_NAME).read_text()


def test_a_refusal_that_echoes_the_token_is_not_printed_or_kept(
    voice_tail, collector, token_file
):
    today = datetime.now().astimezone().isoformat(timespec="milliseconds")
    append(voice_tail, {**COMMAND, "ts": today})
    collector.status, collector.echo = 401, True
    done = run_child(voice_tail, collector.url, token_file)
    assert done.returncode == 1
    assert TOKEN not in done.stdout + done.stderr
    assert "holding" in done.stdout
    for path in voice_tail.iterdir():
        assert TOKEN not in path.read_text()


def test_without_a_token_file_the_child_holds_and_sends_nothing(
    voice_tail, collector, tmp_path
):
    today = datetime.now().astimezone().isoformat(timespec="milliseconds")
    append(voice_tail, {**COMMAND, "ts": today})
    done = run_child(voice_tail, collector.url, tmp_path / "missing.token")
    assert done.returncode == 1
    assert collector.requests == []


def test_a_redirect_does_not_carry_the_token_to_another_host(voice_tail):
    seen = []

    class Recorder(BaseHTTPRequestHandler):
        def handle_any(self):
            seen.append((self.command, self.headers.get("Authorization")))
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_GET = do_POST = handle_any

        def log_message(self, *args):
            pass

    sink = HTTPServer(("127.0.0.1", 0), Recorder)
    sink_url = f"http://127.0.0.1:{sink.server_address[1]}/elsewhere"

    class Redirect(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(302)  # urllib follows 302 for a POST, as a GET
            self.send_header("Location", sink_url)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Redirect)
    for each in (sink, server):
        threading.Thread(target=each.serve_forever, daemon=True).start()
    try:
        append(voice_tail, COMMAND)
        url = f"http://127.0.0.1:{server.server_address[1]}/v1/logs"
        assert cycle(voice_tail, url) == (0, forward.HELD)
        assert seen == []
    finally:
        for each in (sink, server):
            each.shutdown()
            each.server_close()


def test_a_token_file_holding_a_header_break_is_not_used(tmp_path):
    path = tmp_path / "t"
    path.write_text("abc\r\nX-Evil: 1")
    assert forward.read_token(path) is None


def test_a_second_child_on_a_state_another_child_owns_sends_nothing(
    voice_tail, collector, token_file
):
    append(voice_tail, {**COMMAND, "ts": datetime.now().astimezone().isoformat()})
    voice_tail.mkdir(parents=True, exist_ok=True)
    with open(voice_tail / "forward.lock", "w") as owner:
        fcntl.flock(owner, fcntl.LOCK_EX)
        second = run_child(voice_tail, collector.url, token_file)
    assert second.returncode == 0
    assert collector.requests == []
    # Without the owner the same child sends the line, so the line was there to be sent.
    assert run_child(voice_tail, collector.url, token_file).returncode == 0
    assert len(collector.records()) == 1


@pytest.mark.skipif(
    not Path("/usr/bin/python3").exists(), reason="no system python on this machine"
)
def test_the_child_runs_under_the_system_python_a_launchd_talon_finds_first(
    voice_tail, collector, token_file
):
    # Talon started by launchd or `open` has no Homebrew ahead of /usr/bin on PATH (3.9 on macOS).
    append(voice_tail, {**COMMAND, "ts": datetime.now().astimezone().isoformat()})
    done = subprocess.run(
        [
            "/usr/bin/python3",
            str(forward_proc.SCRIPT),
            "--once",
            "--dir",
            str(voice_tail),
            "--url",
            collector.url,
            "--token-file",
            str(token_file),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        cwd="/",
        # ~/.talon/bin/python exports PYTHONHOME, which breaks the system python.
        env={k: v for k, v in os.environ.items() if not k.startswith("PYTHON")},
    )
    assert done.returncode == 0, done.stderr
    assert len(collector.records()) == 1


# ── the Talon-side runner ──


def python_child(code):
    return lambda: [sys.executable, "-c", code]


def test_the_runner_starts_one_child_and_does_not_start_another_while_it_runs(tmp_path):
    runner = forward_proc.ForwardRunner(
        python_child("import time; time.sleep(30)"), tmp_path / "forward.log"
    )
    try:
        runner.tick()
        first = runner.proc
        for _ in range(5):
            runner.tick()
        assert runner.proc is first and runner.running
    finally:
        runner.stop()
    assert not runner.running


def test_a_child_that_dies_is_restarted_only_after_a_back_off(tmp_path):
    now = [0.0]
    runner = forward_proc.ForwardRunner(
        python_child("pass"), tmp_path / "forward.log", clock=lambda: now[0]
    )
    runner.tick()
    runner.proc.wait(timeout=10)
    starts = []
    for second in (1, 5, 9, 11):
        now[0] = second
        runner.tick()
        starts.append(runner.proc is not None)
    assert starts == [False, False, False, True]
    runner.proc.wait(timeout=10)
    now[0] = 12  # a second crash right away doubles the wait
    runner.tick()
    now[0] = 12 + 2 * forward_proc.FIRST_BACKOFF - 1
    runner.tick()
    assert runner.proc is None
    now[0] = 12 + 2 * forward_proc.FIRST_BACKOFF
    runner.tick()
    assert runner.proc is not None
    runner.stop()


def test_the_runner_starts_no_thread_and_passes_only_the_token_path(tmp_path):
    before = threading.active_count()
    argv = forward_proc.child_argv(
        "python3", tmp_path, forward.DEFAULT_URL, tmp_path / "sender.token", 10
    )
    runner = forward_proc.ForwardRunner(
        lambda: [sys.executable, "-c", "pass"], tmp_path / "l"
    )
    runner.tick()
    runner.proc.wait(timeout=10)
    assert threading.active_count() == before
    assert argv[argv.index("--token-file") + 1] == str(tmp_path / "sender.token")


def test_a_start_that_fails_does_not_raise_into_talon(tmp_path):
    def broken():
        raise OSError("no python")

    runner = forward_proc.ForwardRunner(broken, tmp_path / "forward.log")
    runner.tick()
    assert runner.proc is None


def test_the_talon_glue_keeps_the_child_running_from_a_cron_tick(
    voice_tail, talon_settings, monkeypatch
):
    import talon

    from trillium.voice_activity import voice_forward

    talon_settings.set("user.voice_forward_url", forward.DEFAULT_URL)
    talon_settings.set("user.voice_forward_token_file", str(forward.DEFAULT_TOKEN_FILE))
    started = []
    monkeypatch.setattr(
        forward_proc.ForwardRunner, "tick", lambda self: started.append(self._argv_fn())
    )
    voice_forward._on_ready()
    ticks = [
        job for job in talon.cron._jobs if job.get("callback") == voice_forward._tick
    ]
    assert ticks, "the tick is registered with cron"
    voice_forward._tick()
    [argv] = started
    assert argv[argv.index("--url") + 1] == forward.DEFAULT_URL
    assert argv[argv.index("--dir") + 1] == str(voice_tail)
