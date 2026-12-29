"""A Twitch request that gets no answer gives up within its time limit.

talon_hud's stream poller calls twitch_helix on Talon's timer thread, and one
Mac's talon.log showed that thread stalled for 18 s six times in two days and
for 300 s once (curl's own connect timeout) while curl waited on Twitch. These
tests point the helper at a local socket that accepts and never answers, and at
a stand-in curl that never exits, and time how long the call blocks.
"""

import os
import shutil
import socket
import threading
import time

import pytest

from trillium.plugin.twitch import twitch_auth

LIMIT = 1


@pytest.fixture
def silent_server():
    """A local TCP port that accepts connections and never sends a byte."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    held = []
    stop = threading.Event()

    def accept():
        listener.settimeout(0.2)
        while not stop.is_set():
            try:
                conn, _ = listener.accept()
                held.append(conn)
            except OSError:
                continue

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{listener.getsockname()[1]}/helix/streams"
    stop.set()
    thread.join(2)
    for conn in held:
        conn.close()
    listener.close()


def _timed_call(url):
    """(seconds blocked, result), or (None, None) if still blocked after 10 s."""
    out = {}

    def run():
        start = time.monotonic()
        out["result"] = twitch_auth.http_request(url, headers={"Client-Id": "x"})
        out["seconds"] = time.monotonic() - start

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(10)
    return out.get("seconds"), out.get("result")


@pytest.mark.skipif(shutil.which("curl") is None, reason="curl is not installed")
def test_request_to_a_server_that_never_answers_gives_up(silent_server, monkeypatch):
    monkeypatch.setattr(twitch_auth, "CURL_MAX_TIME", LIMIT)

    seconds, result = _timed_call(silent_server)

    assert seconds is not None, "http_request still blocked after 10 s"
    assert seconds < LIMIT + 1.5
    assert result == {}


def test_a_curl_that_never_exits_is_stopped(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stand_in = bin_dir / "curl"
    stand_in.write_text("#!/bin/sh\nexec sleep 60\n")
    stand_in.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(twitch_auth, "CURL_MAX_TIME", LIMIT)

    seconds, result = _timed_call("http://127.0.0.1:9/helix/streams")

    assert seconds is not None, "http_request still blocked after 10 s"
    assert seconds < LIMIT + twitch_auth._CURL_KILL_GRACE + 1.5
    assert result == {}
