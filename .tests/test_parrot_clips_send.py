"""Parrot clip sender: what goes to the trainer's POST /inbox, and what stays on disk when it is down.

Contract source: parrot-trainer's inbox (JSON {sidecar, window_wav base64}; 202 new, 200 duplicate;
a flagged false fire carries `false_fire`, the pattern name as Talon wrote it in `fired`).
"""

import base64
import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
import pytest

_DIR = Path(__file__).resolve().parent.parent / "trillium/plugin/parrot"
SR = 16000


def _load(name, file):
    spec = importlib.util.spec_from_file_location(name, _DIR / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def clips():
    return _load("parrot_clips_under_test_send", "parrot_clips.py")


@pytest.fixture
def send():
    return _load("parrot_clips_send_under_test", "parrot_clips_send.py")


class Frame:
    def __init__(self, power, classes):
        self.power, self.classes = power, classes


def event(svc, classes, fired=()):
    """One sound event, saved the way the live path saves it."""
    rng = np.random.default_rng(len(classes))
    for chunk in (np.zeros(SR // 2, dtype=np.float32),):
        _play(svc, chunk, 0.0)
    svc.tick(50.0)
    svc.frame(Frame(50.0, classes), set(fired), lambda f, a: {})
    audio = rng.normal(0, 0.05, SR).astype(np.float32)
    _play(svc, audio, 50.0)
    _play(svc, np.zeros(SR, dtype=np.float32), 0.0)
    svc.drain()


def _play(svc, audio, power):
    n = SR // 100
    for i in range(0, len(audio), n):
        svc.feed(audio[i : i + n])
        svc.t[0] += 0.01
        svc.tick(power)


@pytest.fixture
def svc(clips, tmp_path):
    t = [100.0]
    s = clips.ClipService(clock=lambda: t[0], wall=lambda: 1_700_000_000.0 + t[0])
    s.t = t
    s.configure(enabled=True, root=str(tmp_path / "pc"), sample_rate=SR)
    return s


def metas(svc):
    return {
        p.stem: json.loads(p.read_text())
        for p in (svc.store.root / "_meta").glob("*.json")
    }


class Trainer:
    """Records POST /inbox bodies; answers `status` (a list is consumed one per request)."""

    def __init__(self, status=202):
        self.status = status
        self.health = {"ok": True}  # today's trainer says nothing about sidecar_only
        self.got = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                outer.got.append(
                    {
                        "path": self.path,
                        "auth": self.headers.get("Authorization"),
                        "type": self.headers.get("Content-Type"),
                        "json": json.loads(body),
                    }
                )
                st = (
                    outer.status.pop(0)
                    if isinstance(outer.status, list)
                    else outer.status
                )
                self.send_response(st)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):
                raw = json.dumps(outer.health).encode()
                self.send_response(200 if self.path == "/health" else 404)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def trainer():
    t = Trainer()
    yield t
    t.close()


def test_missed_clip_goes_to_inbox_with_its_window_and_bearer_token(
    clips, send, svc, trainer, tmp_path
):
    (tmp_path / "token").write_text("s3cret\n")
    _play(svc, np.random.default_rng(1).normal(0, 0.05, SR * 2).astype(np.float32), 0.0)
    assert svc.mark_missed("kitty_cmere_tongue_click")
    svc.drain()
    (ident,) = metas(svc)
    sender = send.ClipSender(svc.store, trainer.url, str(tmp_path / "token"))
    sender.enqueue(ident)
    assert sender.run_once()
    (got,) = trainer.got
    assert got["path"] == "/inbox" and got["type"] == "application/json"
    assert got["auth"] == "Bearer s3cret"
    side = got["json"]["sidecar"]
    assert side["id"] == ident and side["intended"] == "kitty_cmere_tongue_click"
    assert "false_fire" not in side and "upload" not in side
    window = (svc.store.root / metas(svc)[ident]["source_wav"]).read_bytes()
    assert base64.b64decode(got["json"]["window_wav"]) == window
    assert metas(svc)[ident]["sent_at"]
    assert sender.run_once() and len(trainer.got) == 1  # not sent twice


def test_false_fire_is_sent_with_the_pattern_name_even_after_a_plain_send(
    clips, send, svc, trainer
):
    svc.configure(enabled=True, root=str(svc.store.root), auto_sample=1.0)
    event(svc, {"background_noise_talking": 0.9, "silence": 0.1})
    (ident,) = metas(svc)
    sender = send.ClipSender(svc.store, trainer.url)
    sender.enqueue(ident)
    assert sender.run_once() and len(trainer.got) == 1  # sampled negative
    svc.store.update_meta(ident, false_fire="kitty-cmere")
    sender.enqueue(ident)
    assert sender.run_once()
    plain, wrong = (g["json"]["sidecar"] for g in trainer.got)
    assert "false_fire" not in plain
    assert wrong["false_fire"] == "kitty-cmere" and wrong["id"] == f"{ident}-wrong"


def test_unreachable_trainer_keeps_clips_and_backlog_goes_before_newer_ones(
    clips, send, svc, tmp_path
):
    svc.configure(enabled=True, root=str(svc.store.root), auto_sample=1.0)
    event(svc, {"background_noise_talking": 0.9})
    event(svc, {"background_noise_regular": 0.9})
    first, second = sorted(metas(svc))

    def down(url, body, token):
        raise ConnectionRefusedError("trainer asleep")

    sender = send.ClipSender(svc.store, "http://127.0.0.1:9", post=down)
    sender.enqueue(second)
    assert sender.run_once() is False
    assert not any("sent_at" in m for m in metas(svc).values())

    seen = []
    sender2 = send.ClipSender(  # a restart: only the disk remembers
        svc.store,
        "http://t",
        post=lambda u, b, t: seen.append(json.loads(b)["sidecar"]["id"]) or 202,
    )
    sender2.enqueue(second)
    assert sender2.run_once()
    assert seen == [first, second]


def test_trainer_refusal_is_not_retried(clips, send, svc, trainer):
    svc.configure(enabled=True, root=str(svc.store.root), auto_sample=1.0)
    event(svc, {"background_noise_talking": 0.9})
    (ident,) = metas(svc)
    trainer.status = 400
    sender = send.ClipSender(svc.store, trainer.url)
    sender.enqueue(ident)
    assert sender.run_once()
    assert metas(svc)[ident]["rejected_plain"] == 400
    sender.enqueue(ident)
    sender.run_once()
    assert len(trainer.got) == 1


@pytest.mark.parametrize("status", [401, 403, 404, 503])
def test_setup_faults_and_server_errors_keep_the_whole_backlog(
    clips, send, svc, trainer, status
):
    svc.configure(enabled=True, root=str(svc.store.root), auto_sample=1.0)
    event(svc, {"background_noise_talking": 0.9})
    (ident,) = metas(svc)
    trainer.status = [status, 202]
    sender = send.ClipSender(svc.store, trainer.url)
    sender.enqueue(ident)
    assert sender.run_once() is False
    m = metas(svc)[ident]
    assert "sent_at" not in m and not m.get("rejected_plain")
    assert sender.run_once() and metas(svc)[ident]["sent_at"]


def test_a_refused_plain_upload_does_not_block_the_wrong_upload(
    clips, send, svc, trainer
):
    svc.configure(enabled=True, root=str(svc.store.root), auto_sample=1.0)
    event(svc, {"background_noise_talking": 0.9})
    (ident,) = metas(svc)
    trainer.status = [413, 202]
    sender = send.ClipSender(svc.store, trainer.url)
    sender.enqueue(ident)
    assert sender.run_once()  # the plain upload is refused for good
    svc.store.update_meta(ident, false_fire="kitty-cmere")  # flagged afterwards
    sender.enqueue(ident)
    assert sender.run_once()
    m = metas(svc)[ident]
    assert m["rejected_plain"] == 413 and m["sent_wrong_at"]


def test_a_clip_flagged_before_it_is_sent_goes_plain_without_the_flag_and_then_as_wrong(
    clips, send, svc, trainer
):
    svc.configure(enabled=True, root=str(svc.store.root), auto_sample=1.0)
    event(svc, {"background_noise_talking": 0.9})
    (ident,) = metas(svc)
    svc.store.update_meta(ident, false_fire="kitty-cmere")
    sender = send.ClipSender(svc.store, trainer.url)
    sender.enqueue(ident)
    assert sender.run_once()
    plain, wrong = (g["json"]["sidecar"] for g in trainer.got)
    assert plain["id"] == ident and "false_fire" not in plain
    assert wrong["id"] == f"{ident}-wrong" and wrong["false_fire"] == "kitty-cmere"


def test_a_refused_wrong_upload_leaves_the_plain_one_sent(clips, send, svc, trainer):
    svc.configure(enabled=True, root=str(svc.store.root), auto_sample=1.0)
    event(svc, {"background_noise_talking": 0.9})
    (ident,) = metas(svc)
    svc.store.update_meta(ident, false_fire="kitty-cmere")
    trainer.status = [202, 400]
    sender = send.ClipSender(svc.store, trainer.url)
    sender.enqueue(ident)
    assert sender.run_once()
    m = metas(svc)[ident]
    assert m["sent_at"] and m["rejected_wrong"] == 400 and not m.get("rejected_plain")


def test_server_error_keeps_the_clip_for_a_later_pass(clips, send, svc, trainer):
    svc.configure(enabled=True, root=str(svc.store.root), auto_sample=1.0)
    event(svc, {"background_noise_talking": 0.9})
    (ident,) = metas(svc)
    trainer.status = [503, 202]
    sender = send.ClipSender(svc.store, trainer.url)
    sender.enqueue(ident)
    assert sender.run_once() is False and "sent_at" not in metas(svc)[ident]
    assert sender.run_once() and metas(svc)[ident]["sent_at"]


def test_unsampled_ordinary_clips_are_never_sent(clips, send, svc, trainer):
    event(svc, {"background_noise_talking": 0.9})  # sampling is off
    sender = send.ClipSender(svc.store, trainer.url)
    assert sender.run_once() and trainer.got == []


def test_service_starts_a_sender_only_with_a_trainer_url(clips, svc):
    svc.sender_factory = lambda store, url, token: type(
        "S",
        (),
        {
            "store": store,
            "url": url,
            "token_file": token,
            "start": lambda s: None,
            "stop": lambda s: None,
        },
    )()
    root = str(svc.store.root)
    svc.configure(enabled=True, root=root)
    assert svc.sender is None
    svc.configure(enabled=True, root=root, trainer_url="http://t:1")
    assert svc.sender.url == "http://t:1" and svc.sender.store is svc.store
    first = svc.sender
    svc.configure(enabled=True, root=root, trainer_url="http://t:1")
    assert svc.sender is first and first.store is svc.store  # same uploader, new store
    svc.configure(enabled=False, root=root)
    assert svc.sender is None


def thirty_one_fires(svc):
    for _ in range(31):
        event(svc, {"lip_pop": 0.99}, fired={"lip-pop"})
    return sorted(metas(svc))


def test_a_sidecar_alone_waits_until_health_says_the_trainer_takes_it(
    clips, send, svc, trainer
):
    """Intent: today's trainer would refuse a sidecar alone for good, so it is held."""
    idents = thirty_one_fires(svc)
    now = [0.0]
    sender = send.ClipSender(svc.store, trainer.url, clock=lambda: now[0])
    assert sender.run_once()
    assert [g["json"]["sidecar"]["id"] for g in trainer.got] == idents[:30]
    assert all("window_wav" in g["json"] for g in trainer.got)
    assert "rejected_plain" not in metas(svc)[idents[30]]

    trainer.health = {"ok": True, "sidecar_only": True}
    now[0] = 601.0  # past the ten minutes before the trainer is asked again
    assert sender.run_once()
    last = trainer.got[30]["json"]
    assert set(last) == {"sidecar"}
    assert last["sidecar"]["id"] == idents[30] and last["sidecar"]["sidecar_only"]
    assert metas(svc)[idents[30]]["sent_at"]
    assert sender.run_once() and len(trainer.got) == 31


def test_a_held_sidecar_outlives_the_clip_count_cap(clips, send, svc, trainer):
    """Intent: the trainer's count stays exact although the store rolls over."""
    idents = thirty_one_fires(svc)
    svc.store.max_clips = 0
    svc.store.prune()
    assert metas(svc) == {}
    trainer.health = {"sidecar_only": True}
    assert send.ClipSender(svc.store, trainer.url).run_once()
    assert [g["json"]["sidecar"]["id"] for g in trainer.got] == [idents[30]]


def test_discard_keeps_unsent_practice_clips_home_and_tells_the_trainer(
    clips, send, svc, trainer
):
    """Intent: "parrot practice discard" marks the batch unused and tells the trainer."""
    _play(svc, np.zeros(SR, dtype=np.float32), 0.0)
    batch = svc.start_practice("lip_pop")
    event(svc, {"lip_pop": 0.99})
    svc.discard_practice()
    svc.drain()
    sender = send.ClipSender(svc.store, trainer.url)
    assert sender.run_once() and trainer.got == []

    trainer.health = {"sidecar_only": True}
    sender = send.ClipSender(svc.store, trainer.url)
    assert sender.run_once()
    (got,) = trainer.got
    record = got["json"]["sidecar"]
    assert set(got["json"]) == {"sidecar"}
    assert (record["id"], record["kind"], record["batch"], record["intended"]) == (
        f"{batch}-discard",
        "discard",
        batch,
        "lip_pop",
    )


def test_a_false_fire_past_the_daily_cap_is_not_marked_as_without_audio(
    clips, send, svc, trainer
):
    """Intent: "parrot wrong" sends the audio, so its sidecar must not say it has none."""
    ident = thirty_one_fires(svc)[30]
    svc.store.update_meta(ident, false_fire="lip-pop")
    sender = send.ClipSender(svc.store, trainer.url)
    sender.enqueue(ident)
    assert sender.run_once()
    (wrong,) = [
        g["json"] for g in trainer.got if g["json"]["sidecar"]["id"] == f"{ident}-wrong"
    ]
    assert "window_wav" in wrong and "sidecar_only" not in wrong["sidecar"]
