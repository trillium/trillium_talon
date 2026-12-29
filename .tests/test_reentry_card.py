"""The re-entry card's events reach Sidecar from one sender thread.

Talon logs a stack-trace warning for every thread a user script starts, and the card
started one per spoken phrase: about 1,400 in one evening of one Mac's Talon log.
Sidecar is a local HTTP stand-in; the token file is a temporary one."""

import gc
import importlib.util
import json
import threading
import warnings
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


@pytest.fixture
def strict_sidecar(tmp_path, monkeypatch):
    """Sidecar's own check of a voice.phrase body (internal/server/events.go):
    text must be a string of at most 2000 characters with no control
    characters other than newline and tab, or the answer is 400."""
    received = []
    arrived = threading.Event()

    def acceptable(text):
        return (
            isinstance(text, str)
            and len(text) <= 2000
            and all(c >= " " or c in "\n\t" for c in text)
        )

    class Events(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            ok = acceptable(body.get("text"))
            received.append((202 if ok else 400, body.get("text")))
            self.send_response(202 if ok else 400)
            self.send_header("Content-Length", "0")
            self.end_headers()
            arrived.set()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Events)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    token = tmp_path / "token"
    token.write_text("test-token\n")
    monkeypatch.setattr(rc, "URL", f"http://127.0.0.1:{server.server_port}/v1/events")
    monkeypatch.setattr(rc, "TOKEN_FILE", token)
    yield received, arrived
    server.shutdown()
    server.server_close()


def _spoken(received, arrived, event):
    arrived.clear()
    rc.on_phrase(event)
    assert arrived.wait(10)
    return received[-1]


def test_talon_phrase_words_reach_sidecar_as_one_string(strict_sidecar):
    """Talon's post:phrase event holds the words as a list."""
    received, arrived = strict_sidecar
    assert _spoken(received, arrived, {"text": ["snap", "left"]}) == (
        202,
        "snap left",
    )


def test_long_phrase_and_control_characters_still_accepted(strict_sidecar):
    received, arrived = strict_sidecar
    status, text = _spoken(
        received, arrived, {"text": ["say\x07", "word"] + ["many"] * 600}
    )
    assert status == 202
    assert text.startswith("say word many")
    assert len(text) <= 2000


def test_empty_phrase_sends_nothing(strict_sidecar):
    received, _ = strict_sidecar
    rc.on_phrase({"text": []})
    rc.on_phrase(None)
    rc._sender.submit(lambda: None).result(10)
    assert received == []


def test_refused_event_leaves_no_resource_warning(strict_sidecar):
    """Python logged an "Implicitly cleaning up <HTTPError 400>" ResourceWarning
    for every refused event while the error went unclosed."""
    received, _ = strict_sidecar
    # Earlier tests' garbage would otherwise be collected, and warn, in here.
    gc.collect()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        rc._post({"type": "voice.phrase", "text": ["not", "a", "string"]})
        gc.collect()
    assert received and received[-1][0] == 400
    assert [w for w in caught if issubclass(w.category, ResourceWarning)] == []
