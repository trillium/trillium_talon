"""The re-entry card's events reach Sidecar from one sender thread.

Talon logs a stack-trace warning for every thread a user script starts, and the card
started one per spoken phrase: about 1,400 in one evening of one Mac's Talon log.
Sidecar is a local HTTP stand-in; the token file is a temporary one."""

import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parent.parent / "plugin" / "recall" / "reentry_card.py"
_spec = importlib.util.spec_from_file_location("reentry_card_under_test", _PATH)
rc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rc)

PHRASES = [f"phrase {n}" for n in range(20)]


@pytest.fixture
def sidecar(tmp_path, monkeypatch):
    received = []
    all_in = threading.Event()

    class Events(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.append(
                (self.headers["Authorization"], json.loads(body.decode("utf-8")))
            )
            self.send_response(202)
            self.end_headers()
            if len(received) == len(PHRASES):
                all_in.set()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Events)
    serving = threading.Thread(target=server.serve_forever, daemon=True)
    serving.start()
    token = tmp_path / "token"
    token.write_text("test-token\n")
    monkeypatch.setattr(rc, "URL", f"http://127.0.0.1:{server.server_port}/v1/events")
    monkeypatch.setattr(rc, "TOKEN_FILE", token)
    yield received, all_in
    server.shutdown()
    server.server_close()


def test_events_share_one_sender_thread_and_arrive_in_order(sidecar, monkeypatch):
    received, all_in = sidecar
    started = []
    real_start = threading.Thread.start

    def recording_start(thread):
        started.append(thread.name)
        real_start(thread)

    monkeypatch.setattr(threading.Thread, "start", recording_start)
    for text in PHRASES:
        rc.emit({"type": "voice.phrase", "text": text})
    assert all_in.wait(10)
    assert len(started) <= 1
    assert received == [
        ("Bearer test-token", {"type": "voice.phrase", "text": text})
        for text in PHRASES
    ]
