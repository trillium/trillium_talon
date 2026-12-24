"""Parrot clips: RAM ring, event clips, 'parrot missed', caps, and the no-IO audio path."""

import builtins
import importlib.util
import json
import os
import time
import types
import wave
from pathlib import Path

import numpy as np
import pytest

_FILE = (
    Path(__file__).resolve().parent.parent / "trillium/plugin/parrot/parrot_clips.py"
)
SR = 16000


@pytest.fixture
def clips():
    spec = importlib.util.spec_from_file_location("parrot_clips_under_test", _FILE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def make_service(clips, tmp_path, **kw):
    t = [100.0]
    svc = clips.ClipService(clock=lambda: t[0], wall=lambda: 1_700_000_000.0 + t[0])
    svc.t = t
    svc.configure(enabled=True, root=str(tmp_path / "pc"), sample_rate=SR, **kw)
    return svc


def click_audio(seconds=0.1, at=0.04, amp=0.5, seed=0):
    """Quiet noise with a short loud burst, float32 like the mic callback."""
    rng = np.random.default_rng(seed)
    x = rng.normal(0, 0.002, int(SR * seconds)).astype(np.float32)
    a = int(SR * at)
    x[a : a + 160] += (amp * np.hanning(160)).astype(np.float32)
    return x


def play(svc, audio, step=0.01, power=0.0):
    """Feed audio in 10ms chunks, ticking the clock like real frames."""
    n = int(SR * step)
    for i in range(0, len(audio), n):
        svc.feed(audio[i : i + n])
        svc.t[0] += step
        svc.tick(power)


class Frame:
    def __init__(self, power, classes):
        self.power, self.classes = power, classes


def read_wav(p):
    with wave.open(str(p)) as w:
        return w.getframerate(), w.getnframes()


def metas(tmp_path):
    return [
        json.loads(p.read_text()) for p in (tmp_path / "pc" / "_meta").glob("*.json")
    ]


def test_ring_wraps_and_snapshot_is_the_latest(clips):
    ring = clips.AudioRing(SR, 1.0)
    ring.write(np.arange(SR * 3 // 2, dtype=np.int16))  # wraps once
    pcm, start = ring.snapshot(ring.total, 100)
    assert start == SR * 3 // 2 - 100
    assert list(pcm) == list(range(SR * 3 // 2 - 100, SR * 3 // 2))


def test_ring_scales_float_and_clips(clips):
    ring = clips.AudioRing(SR, 1.0)
    ring.write(np.array([0.5, -2.0, 2.0], dtype=np.float32))
    pcm, _ = ring.snapshot(ring.total, 3)
    assert list(pcm) == [16383, -32768, 32767]


def test_segments_find_the_click_not_the_noise_floor(clips):
    segs = clips.find_segments((click_audio(1.0, 0.4) * 32767).astype(np.int16), SR)
    assert segs and 330 <= segs[0]["start_ms"] <= 420
    assert segs[0]["end_ms"] - segs[0]["start_ms"] < 150


def test_segments_none_in_silence(clips):
    assert clips.find_segments(np.zeros(SR, dtype=np.int16), SR) == []


def test_event_saves_clip_and_sidecar_with_rejected_near_miss(clips, tmp_path):
    svc = make_service(clips, tmp_path)
    play(svc, np.zeros(SR, dtype=np.float32))
    classes = {"lip_pop": 0.6, "alviolar_tongue_click": 0.3, "silence": 0.1, "x": 0.0}
    svc.tick(50.0)  # event opens
    svc.frame(Frame(50.0, classes), set(), lambda f, a: {"tongue-click": "throttled"})
    play(svc, click_audio(1.0, 0.05), power=50.0)
    play(svc, np.zeros(SR, dtype=np.float32), power=0.0)
    svc.drain()
    root = tmp_path / "pc"
    (m,) = metas(tmp_path)
    assert m["kind"] == "auto" and m["fired"] == [] and m["confirmed"] is False
    assert m["suppressed"] == {"tongue-click": "throttled"}
    assert [p["label"] for p in m["probabilities"]] == [
        "lip_pop",
        "alviolar_tongue_click",
        "silence",
    ]
    assert m["detected_label"] == "lip_pop" and m["power"] == 50.0
    assert read_wav(root / m["source_wav"])[0] == SR
    assert m["start_ms"] is not None and m["end_ms"] > m["start_ms"]
    assert (root / m["segment_wav"]).exists()
    for k in (
        "source_wav",
        "start_ms",
        "end_ms",
        "label",
        "intended",
        "detected_label",
        "probabilities",
        "confirmed",
    ):
        assert k in m


def test_missed_works_with_no_event_ever_detected(clips, tmp_path):
    svc = make_service(clips, tmp_path)
    play(svc, click_audio(6.0, 3.0), power=0.0)  # sound never crossed the floor
    assert svc.mark_missed("alviolar_tongue_click")
    svc.drain()
    root = tmp_path / "pc"
    (m,) = metas(tmp_path)
    assert m["kind"] == "missed" and m["intended"] == "alviolar_tongue_click"
    assert m["intended_but_missed"] is True and m["detected_label"] is None
    assert m["source_wav"].startswith("_source/alviolar_tongue_click/")
    assert m["segment_wav"].startswith("alviolar_tongue_click/")
    assert read_wav(root / m["source_wav"])[1] == SR * 5  # the whole buffer window
    # training layout: the sound folder holds only the trimmed wav
    assert [p.suffix for p in (root / "alviolar_tongue_click").iterdir()] == [".wav"]


def test_missed_without_sound_goes_to_unlabeled(clips, tmp_path):
    svc = make_service(clips, tmp_path)
    play(svc, click_audio(2.0, 1.0))
    svc.mark_missed(None)
    svc.drain()
    (m,) = metas(tmp_path)
    assert m["intended"] is None and m["segment_wav"].startswith("unlabeled/")


def test_missed_links_the_recent_auto_clip(clips, tmp_path):
    svc = make_service(clips, tmp_path)
    svc.tick(50.0)
    svc.frame(Frame(50.0, {"hiss_sound": 0.9}), {"hiss"}, lambda f, a: {})
    play(svc, click_audio(1.0, 0.05), power=50.0)
    play(svc, np.zeros(SR, dtype=np.float32))
    svc.drain()
    svc.mark_missed("lip_pop")
    svc.drain()
    ms = metas(tmp_path)
    auto = next(m for m in ms if m["kind"] == "auto")
    missed = next(m for m in ms if m["kind"] == "missed")
    assert auto["intended"] == "lip_pop" and auto["intended_but_missed"]
    assert missed["linked_clip"] == auto["id"] and missed["fired"] == ["hiss"]
    assert missed["detected_label"] == "hiss_sound"


def test_kill_switch_drops_ram_and_stops_everything(clips, tmp_path):
    svc = make_service(clips, tmp_path)
    play(svc, click_audio(1.0))
    svc.configure(enabled=False, root=str(tmp_path / "pc"))
    assert svc.ring is None and not svc.enabled
    svc.feed(click_audio(1.0))
    svc.tick(99.0)
    assert svc.mark_missed("x") is False
    assert not (tmp_path / "pc").exists()


def test_prune_count_cap_keeps_labeled_over_auto(clips, tmp_path):
    svc = make_service(clips, tmp_path, max_clips=3)
    for i in range(5):
        play(svc, click_audio(1.0, 0.1, seed=i))
        if i == 0:
            svc.mark_missed("lip_pop")
        svc.tick(50.0)
        svc.frame(Frame(50.0, {"silence": 1.0}), set(), None)
        play(svc, np.zeros(SR, dtype=np.float32))
        svc.drain()
    ms = metas(tmp_path)
    assert len(ms) <= 3
    assert any(m["kind"] == "missed" for m in ms)


def test_prune_size_cap_removes_everything_at_zero(clips, tmp_path):
    svc = make_service(clips, tmp_path)
    play(svc, click_audio(2.0, 1.0))
    svc.mark_missed("lip_pop")
    svc.drain()
    store = clips.ClipStore(tmp_path / "pc", max_mb=0.0, max_age_days=30, max_clips=99)
    assert store.prune() == 1
    assert not list((tmp_path / "pc").rglob("*.wav"))


def spy_on_sidecar_reads(monkeypatch, tmp_path) -> list:
    """Record every read or listing of the sidecar folder until monkeypatch.undo()."""
    meta_dir = tmp_path / "pc" / "_meta"
    touched = []
    for name in ("read_text", "read_bytes", "glob", "iterdir"):
        orig = getattr(Path, name)

        def spy(self, *a, _orig=orig, _name=name, **k):
            if meta_dir in (self, self.parent):
                touched.append((_name, self.name))
            return _orig(self, *a, **k)

        monkeypatch.setattr(Path, name, spy)
    return touched


def test_a_save_at_the_cap_reads_no_other_sidecar(clips, tmp_path, monkeypatch):
    """Intent: once the store is at its cap, a save costs its own files, not a pass over every clip."""
    svc = make_service(clips, tmp_path, max_clips=3)
    for _ in range(3):
        sound_event(svc, {"background_noise_talking": 0.9})
    before = sorted(m["id"] for m in metas(tmp_path))
    touched = spy_on_sidecar_reads(monkeypatch, tmp_path)
    for _ in range(2):
        sound_event(svc, {"background_noise_talking": 0.9})
    monkeypatch.undo()
    assert touched == []
    after = sorted(m["id"] for m in metas(tmp_path))
    assert len(after) == 3 and after[0] == before[2]  # the two oldest went
    assert len(list((tmp_path / "pc" / "_source").rglob("*.wav"))) == 3


def test_a_reloaded_clip_keeper_prunes_the_clips_already_on_disk(clips, tmp_path):
    """Intent: after Talon reloads, the caps cover clips saved before the reload."""
    first = make_service(clips, tmp_path)
    for _ in range(4):
        sound_event(first, {"background_noise_talking": 0.9})
    old = sorted(m["id"] for m in metas(tmp_path))
    reloaded = make_service(clips, tmp_path, max_clips=2)
    reloaded.t[0] = first.t[0]
    sound_event(reloaded, {"background_noise_talking": 0.9})
    kept = sorted(m["id"] for m in metas(tmp_path))
    assert len(kept) == 2 and kept[0] == old[-1] and kept[1] not in old


def test_the_age_and_size_caps_still_hold_once_the_store_is_running(clips, tmp_path):
    """Intent: the size and age caps cover every clip, not only the count cap."""
    svc = make_service(clips, tmp_path)
    for _ in range(4):
        sound_event(svc, {"background_noise_talking": 0.9})
    clip_bytes = sum(f.stat().st_size for f in (tmp_path / "pc").rglob("*.*"))
    svc.store.max_bytes = clip_bytes // 2
    svc.store.prune()
    left = sum(f.stat().st_size for f in (tmp_path / "pc").rglob("*.*"))
    assert 0 < left <= clip_bytes // 2
    kept = len(metas(tmp_path))
    assert kept > 0
    assert svc.store.prune(now=time.time() + 31 * 86400) == kept
    assert metas(tmp_path) == []
    assert not list((tmp_path / "pc").rglob("*.wav"))


def test_a_clip_flagged_after_saving_outlives_plain_clips_past_the_cap(clips, tmp_path):
    """Intent: a mark made after the save, such as "parrot wrong", still protects the clip."""
    svc = make_service(clips, tmp_path, max_clips=2)
    sound_event(svc, {"lip_pop": 0.99}, fired={"lip-pop"})
    (flagged,) = metas(tmp_path)
    svc.store.update_meta(flagged["id"], false_fire="lip-pop")
    for _ in range(3):
        sound_event(svc, {"background_noise_talking": 0.9})
    ms = metas(tmp_path)
    assert len(ms) == 2 and flagged["id"] in {m["id"] for m in ms}


def test_a_cap_change_applies_on_the_next_save_without_a_rescan(
    clips, tmp_path, monkeypatch
):
    """Intent: re-applying the settings, as Talon does when one changes, keeps the index."""
    svc = make_service(clips, tmp_path)
    for _ in range(3):
        sound_event(svc, {"background_noise_talking": 0.9})
    svc.configure(enabled=True, root=str(tmp_path / "pc"), sample_rate=SR, max_clips=1)
    touched = spy_on_sidecar_reads(monkeypatch, tmp_path)
    sound_event(svc, {"background_noise_talking": 0.9})
    monkeypatch.undo()
    assert touched == []
    assert len(metas(tmp_path)) == 1


def test_full_queue_drops_instead_of_blocking(clips, tmp_path):
    svc = make_service(clips, tmp_path)
    svc.queue.put = lambda *a, **k: pytest.fail("must not use blocking put")
    svc.queue = type(
        "Q",
        (),
        {
            "put_nowait": lambda self, j: (_ for _ in ()).throw(
                __import__("queue").Full()
            )
        },
    )()
    t0 = time.perf_counter()
    assert [svc._submit({"kind": "x"}) for _ in range(50)] == [False] * 50
    assert time.perf_counter() - t0 < 0.5 and svc.dropped == 50


def test_callback_path_does_no_io(clips, tmp_path, monkeypatch):
    svc = make_service(clips, tmp_path)
    submitted = []
    svc.queue = type("Q", (), {"put_nowait": lambda self, j: submitted.append(j)})()

    def boom(*a, **k):
        raise AssertionError("IO on the audio path")

    for owner, name in [
        (builtins, "open"),
        (os, "replace"),
        (os, "makedirs"),
        (os, "stat"),
        (wave, "open"),
        (Path, "mkdir"),
        (Path, "write_text"),
    ]:
        monkeypatch.setattr(owner, name, boom)
    chunk = np.zeros(160, dtype=np.float32)
    for i in range(400):
        svc.feed(chunk)
        svc.t[0] += 0.01
        svc.tick(50.0 if 100 < i < 150 else 0.0)
        svc.frame(Frame(50.0, {"a": 1.0}), set(), lambda f, a: {})
    assert submitted  # the event closed and was only handed to the queue


def test_callback_errors_never_escape(clips, tmp_path):
    svc = make_service(clips, tmp_path)
    svc.feed("not audio")
    svc.tick("nan")
    svc.frame(None, None)


def test_install_audio_tap_feeds_ring_and_calls_original(clips, tmp_path):
    svc = make_service(clips, tmp_path)
    seen = []
    system = types.SimpleNamespace(
        on_audio=lambda sid, ts, a: seen.append(len(a)) or "orig"
    )
    assert clips.install_audio_tap(system, svc)
    assert system.on_audio(1, 2, np.zeros(160, dtype=np.float32)) == "orig"
    assert seen == [160] and svc.ring.total == 160


def test_callback_overhead_microbenchmark(clips, tmp_path, capsys):
    svc = make_service(clips, tmp_path)
    svc.queue = type("Q", (), {"put_nowait": lambda self, j: None})()
    chunk = np.random.default_rng(1).normal(0, 0.1, 1600).astype(np.float32)
    n = 5000
    t0 = time.perf_counter()
    for _ in range(n):
        svc.feed(chunk)
    feed_us = (time.perf_counter() - t0) / n * 1e6
    fr = Frame(50.0, {"a": 1.0})
    t0 = time.perf_counter()
    for i in range(n):
        svc.tick(50.0 if i % 40 < 20 else 0.0)
        svc.frame(fr, set(), None)
    tick_us = (time.perf_counter() - t0) / n * 1e6
    with capsys.disabled():
        print(
            f"\nparrot_clips per-callback: feed(100ms chunk)={feed_us:.1f}us tick+frame={tick_us:.1f}us"
        )
    assert feed_us < 500 and tick_us < 200


def test_retired_system_stops_feeding_the_ring(clips, tmp_path, monkeypatch):
    """A model swap retires the old ParrotSystem; its frames must not reach the clip ring beside the new system's."""
    spec = importlib.util.spec_from_file_location(
        "parrot_reload_for_tap", _FILE.with_name("parrot_reload.py")
    )
    reload_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reload_mod)
    monkeypatch.delattr(builtins, reload_mod._KEY, raising=False)
    svc = make_service(clips, tmp_path)
    old = types.SimpleNamespace(
        on_audio=lambda sid, ts, a: None, delegate=None, stream=None
    )
    clips.install_audio_tap(old, svc)
    reload_mod.remember_system(old)
    try:
        assert reload_mod.retire_previous_system()
    finally:
        monkeypatch.delattr(builtins, reload_mod._KEY, raising=False)
    old.on_audio(1, 2, np.zeros(160, dtype=np.float32))
    assert svc.ring.total == 0


# ---- misses kept and sent: parrot wrong, teach new, near-misses, event spans ----


class FakeSender:
    """Stands in for the uploader: records what the worker queued."""

    def __init__(self, store, url, token_file):
        self.store, self.url, self.token_file = store, url, token_file
        self.queued = []

    def start(self):
        pass

    def stop(self):
        pass

    def enqueue(self, ident):
        self.queued.append(ident)


def sound_event(svc, classes, fired=(), audio=None, tail=1.0):
    """One sound event as the live path produces it, then quiet so it closes and saves."""
    svc.tick(50.0)
    svc.frame(Frame(50.0, classes), set(fired), lambda f, a: {})
    play(svc, click_audio(1.0, 0.05) if audio is None else audio, power=50.0)
    play(svc, np.zeros(int(SR * tail), dtype=np.float32))
    svc.drain()


def test_missed_clip_takes_its_span_from_the_overlapping_sound_event(clips, tmp_path):
    """A missed clip's start_ms/end_ms come from the sound event the model half-heard, not the loudest run."""
    svc = make_service(clips, tmp_path)
    play(svc, np.zeros(SR, dtype=np.float32))  # 0-1 s quiet
    burst = np.zeros(int(SR * 0.1), dtype=np.float32)
    burst[:160] = 0.2 * np.hanning(160)
    svc.tick(50.0)
    svc.frame(Frame(50.0, {"alviolar_tongue_click": 0.6, "silence": 0.4}), set(), None)
    play(svc, burst, power=50.0)  # the event, at 1.0 s, quiet
    play(svc, np.zeros(int(SR * 1.9), dtype=np.float32))
    loud = np.zeros(int(SR * 0.1), dtype=np.float32)
    loud[:160] = 0.8 * np.hanning(160)
    play(svc, loud, power=0.0)  # a louder noise at 3.0 s that never opened an event
    play(svc, np.zeros(int(SR * 2.0), dtype=np.float32))
    # the spoken "parrot missed ...": talking opens an event and fires suppress_clicks
    svc.tick(50.0)
    svc.frame(
        Frame(50.0, {"background_noise_talking": 0.999}), {"suppress_clicks"}, None
    )
    play(svc, click_audio(0.5, 0.2, amp=0.1), power=50.0)
    play(
        svc, np.zeros(int(SR * 0.4), dtype=np.float32)
    )  # 6.0 s in all: the window starts at 1.0 s
    svc.drain()
    svc.mark_missed("alviolar_tongue_click")
    svc.drain()
    m = next(x for x in metas(tmp_path) if x["kind"] == "missed")
    assert (
        m["candidates"][0]["start_ms"] >= 1900
    )  # the loudest run is the later noise (3.0 s)
    assert m["segment_from"] == "event"
    assert m["linked_clip"] and m["detected_label"] == "alviolar_tongue_click"
    assert 0 <= m["start_ms"] <= 50 and 100 <= m["end_ms"] <= 250
    sr, frames = read_wav(tmp_path / "pc" / m["segment_wav"])
    assert frames == (m["end_ms"] - m["start_ms"]) * SR // 1000


def test_missed_without_an_overlapping_event_keeps_the_loudest_run(clips, tmp_path):
    svc = make_service(clips, tmp_path)
    play(svc, click_audio(6.0, 3.0), power=0.0)
    svc.mark_missed("lip_pop")
    svc.drain()
    (m,) = metas(tmp_path)
    assert m["segment_from"] == "energy"
    assert m["start_ms"] == m["candidates"][0]["start_ms"]


def test_near_miss_outlives_plain_clips_past_the_cap(clips, tmp_path):
    svc = make_service(clips, tmp_path, max_clips=3)
    heard = {"kitty_cmere_tongue_click": 0.35, "background_noise_talking": 0.6}
    sound_event(svc, heard)  # command sound at 0.35, nothing fired
    (near,) = metas(tmp_path)
    assert near["near_miss"] and near["upload"] == "near_miss"
    svc.store.update_meta(
        near["id"], sent_at=1.0
    )  # already sent: only the near-miss flag keeps it
    for _i in range(5):
        sound_event(svc, {"background_noise_talking": 0.9, "silence": 0.1})
    ms = metas(tmp_path)
    assert len(ms) <= 3
    assert [m["near_miss"] for m in ms].count(True) == 1


def test_talking_with_throttled_triggers_is_not_a_near_miss(clips):
    talking = [{"label": "background_noise_talking", "probability": 0.8}]
    assert not clips.is_near_miss(talking, [], {"kitty-cmere": "throttled"})
    assert clips.is_near_miss(
        [{"label": "lip_pop", "probability": 0.5}], [], {"lip-pop": "throttled"}
    )
    assert not clips.is_near_miss(
        [{"label": "lip_pop", "probability": 0.5}], ["lip-pop"], {}
    )


def test_wrong_flags_the_clip_of_the_last_fired_pattern(clips, tmp_path):
    """'parrot wrong' sets false_fire to the pattern name as written in `fired`."""
    svc = make_service(clips, tmp_path)
    svc.sender_factory = FakeSender
    svc.configure(enabled=True, root=str(tmp_path / "pc"), trainer_url="http://t:1")
    play(svc, np.zeros(SR, dtype=np.float32))
    sound_event(svc, {"kitty_cmere_tongue_click": 0.97}, fired={"kitty-cmere"})
    assert svc.mark_wrong() == "kitty-cmere"
    svc.drain()
    (m,) = metas(tmp_path)
    assert m["fired"] == ["kitty-cmere"] and m["false_fire"] == "kitty-cmere"
    assert m["id"] in svc.sender.queued


def test_wrong_said_before_the_event_closes_still_lands(clips, tmp_path):
    svc = make_service(clips, tmp_path)
    play(svc, np.zeros(SR, dtype=np.float32))
    svc.tick(50.0)
    svc.frame(Frame(50.0, {"lip_pop": 0.99}), {"lip-pop"}, lambda f, a: {})
    play(svc, click_audio(0.3, 0.05), power=50.0)
    assert svc.mark_wrong() == "lip-pop"  # event still open: its clip is not queued yet
    svc.drain()
    play(svc, np.zeros(SR, dtype=np.float32))
    svc.drain()
    (m,) = metas(tmp_path)
    assert m["false_fire"] == "lip-pop"


def test_wrong_with_nothing_fired_does_nothing(clips, tmp_path):
    svc = make_service(clips, tmp_path)
    sound_event(svc, {"background_noise_talking": 0.9})
    assert svc.mark_wrong() is None
    assert (
        "false_fire" not in metas(tmp_path)[0]
        or metas(tmp_path)[0]["false_fire"] is None
    )


def test_wrong_names_the_pattern_that_fired_last(clips, tmp_path):
    svc = make_service(clips, tmp_path)
    play(svc, np.zeros(SR, dtype=np.float32))
    svc.tick(50.0)
    svc.frame(Frame(50.0, {"a": 1.0}), {"hiss"}, lambda f, a: {})
    svc.frame(Frame(50.0, {"a": 1.0}), {"hiss", "clap"}, lambda f, a: {})
    play(svc, click_audio(1.0, 0.05), power=50.0)
    play(svc, np.zeros(SR, dtype=np.float32))
    svc.drain()
    assert svc.mark_wrong() == "clap"


def test_teach_new_keeps_each_sound_in_the_window_as_one_batch(clips, tmp_path):
    svc = make_service(clips, tmp_path, teach_seconds=5.0)
    play(svc, np.zeros(SR, dtype=np.float32))
    assert svc.start_teach()
    sound_event(svc, {"silence": 0.9})
    sound_event(svc, {"silence": 0.9})
    play(svc, np.zeros(SR * 5, dtype=np.float32))  # the window ends
    sound_event(svc, {"silence": 0.9})
    ms = sorted(metas(tmp_path), key=lambda m: m["id"])
    assert [m["kind"] for m in ms] == ["teach", "teach", "auto"]
    assert ms[0]["batch"] == ms[1]["batch"] and ms[2]["batch"] is None
    assert ms[0]["upload"] == "teach" and ms[0]["intended"] is None
    assert ms[0]["segment_wav"].startswith(f"teach/{ms[0]['batch']}/")


def test_fired_clips_upload_as_fired_and_ordinary_ones_as_samples(clips, tmp_path):
    """Intent: fired clips must reach the trainer; talking alone is not a fired sound."""
    svc = make_service(clips, tmp_path, auto_sample=1.0)
    sound_event(svc, {"background_noise_talking": 0.9})
    sound_event(svc, {"lip_pop": 0.99}, fired={"lip-pop"})
    sound_event(svc, {"background_noise_talking": 0.999}, fired={"suppress_clicks"})
    by_fired = {tuple(m["fired"]): m["upload"] for m in metas(tmp_path)}
    assert by_fired == {
        (): "sample",
        ("lip-pop",): "fired",
        ("suppress_clicks",): None,
    }


def test_each_pattern_sends_audio_for_30_fired_clips_a_day(clips, tmp_path):
    """Intent: up to 30 clips per sound per day carry audio, later ones the sidecar alone."""
    svc = make_service(clips, tmp_path)
    for _ in range(31):
        sound_event(svc, {"lip_pop": 0.99}, fired={"lip-pop"})
    sound_event(svc, {"alviolar_tongue_click": 0.99}, fired={"tongue-click"})
    ms = sorted(metas(tmp_path), key=lambda m: m["id"])
    assert {m["upload"] for m in ms} == {"fired"}
    assert [bool(m.get("sidecar_only")) for m in ms] == [False] * 30 + [True, False]
    held = [p.stem for p in (tmp_path / "pc" / "_outbox").glob("*.json")]
    assert held == [ms[30]["id"]]

    svc.t[0] += 86400
    sound_event(svc, {"lip_pop": 0.99}, fired={"lip-pop"})
    newest = max(metas(tmp_path), key=lambda m: m["id"])
    assert not newest.get("sidecar_only")


def test_practice_labels_each_sound_and_leaves_talking_out(clips, tmp_path):
    """Intent: "parrot practice <sound>" keeps labeled clips, without suppress_clicks events."""
    svc = make_service(clips, tmp_path, teach_seconds=20.0)
    play(svc, np.zeros(SR, dtype=np.float32))
    batch = svc.start_practice("lip_pop")
    sound_event(svc, {"lip_pop": 0.99}, fired={"lip-pop"})
    sound_event(svc, {"background_noise_talking": 0.999}, fired={"suppress_clicks"})
    sound_event(svc, {"silence": 0.9})
    play(svc, np.zeros(SR * 20, dtype=np.float32))  # the time limit
    sound_event(svc, {"lip_pop": 0.99})
    ms = sorted(metas(tmp_path), key=lambda m: m["id"])
    assert [m["kind"] for m in ms] == ["practice", "auto", "practice", "auto"]
    first = ms[0]
    assert (first["intended"], first["label"], first["batch"]) == (
        "lip_pop",
        "lip_pop",
        batch,
    )
    assert first["upload"] == "practice" and "sidecar_only" not in first
    assert first["segment_wav"].startswith(f"practice/{batch}/")
    assert ms[1]["batch"] is None and ms[1]["intended"] is None
    assert svc.practice_counts == {batch: 2}


def test_practice_stop_ends_the_batch_and_discard_marks_it(clips, tmp_path):
    """Intent: "parrot practice stop" ends early; "discard" marks the last batch unused."""
    svc = make_service(clips, tmp_path)
    play(svc, np.zeros(SR, dtype=np.float32))
    batch = svc.start_practice("hiss_sound")
    sound_event(svc, {"hiss_sound": 0.99})
    assert svc.stop_practice() == (batch, "hiss_sound")
    assert svc.stop_practice() is None
    sound_event(svc, {"hiss_sound": 0.99})
    assert svc.discard_practice() == (batch, "hiss_sound")
    assert svc.discard_practice() is None
    svc.drain()
    ms = sorted(metas(tmp_path), key=lambda m: m["id"])
    assert [(m["kind"], m.get("discarded", False)) for m in ms] == [
        ("practice", True),
        ("auto", False),
    ]


def test_stop_leaves_a_teach_batch_running(clips, tmp_path):
    """Intent: "parrot practice stop" ends a practice batch, not "parrot teach new"."""
    svc = make_service(clips, tmp_path)
    play(svc, np.zeros(SR, dtype=np.float32))
    svc.start_teach()
    assert svc.stop_practice() is None
    sound_event(svc, {"silence": 0.9})
    assert metas(tmp_path)[0]["kind"] == "teach"


def test_a_sample_share_of_zero_sends_nothing_ordinary(clips, tmp_path):
    svc = make_service(clips, tmp_path, auto_sample=0.0)
    sound_event(svc, {"background_noise_talking": 0.9})
    assert metas(tmp_path)[0]["upload"] is None


def test_sample_rate_picks_that_share_of_clips(clips):
    ids = [f"20261211-10{i // 60:02d}{i % 60:02d}-000" for i in range(2000)]
    share = sum(clips.in_sample(i, 0.1) for i in ids) / len(ids)
    assert 0.07 < share < 0.13
    assert clips.in_sample(ids[0], 0.1) == clips.in_sample(ids[0], 0.1)


def test_spoken_command_after_a_false_fire_does_not_replace_the_flagged_sound(
    clips, tmp_path
):
    """Talking fires suppress_clicks; "parrot wrong" must still flag the sound that fired before it."""
    svc = make_service(clips, tmp_path)
    play(svc, np.zeros(SR, dtype=np.float32))
    sound_event(svc, {"kitty_cmere_tongue_click": 0.97}, fired={"kitty-cmere"})
    sound_event(svc, {"background_noise_talking": 0.999}, fired={"suppress_clicks"})
    assert svc.mark_wrong() == "kitty-cmere"
    svc.drain()
    flagged = [m for m in metas(tmp_path) if m.get("false_fire")]
    assert [m["fired"] for m in flagged] == [["kitty-cmere"]]


def test_wrong_still_lands_after_many_later_events(clips, tmp_path):
    svc = make_service(clips, tmp_path)
    play(svc, np.zeros(SR, dtype=np.float32))
    sound_event(svc, {"lip_pop": 0.99}, fired={"lip-pop"})
    last = svc.last_fired
    for _ in range(20):  # pushes the clip out of the 16 newest events
        sound_event(svc, {"background_noise_talking": 0.9})
    svc.last_fired = last
    assert svc.mark_wrong() == "lip-pop"
    svc.drain()
    assert [m["false_fire"] for m in metas(tmp_path) if m.get("false_fire")] == [
        "lip-pop"
    ]


def test_missed_names_the_sound_not_the_speech_that_asked(clips, tmp_path):
    svc = make_service(clips, tmp_path)
    play(svc, np.zeros(SR, dtype=np.float32))
    sound_event(
        svc, {"lip_pop": 0.4, "background_noise_talking": 0.5}
    )  # the sound, half-heard
    sound_event(
        svc, {"background_noise_talking": 0.999}, fired={"suppress_clicks"}
    )  # "parrot missed pop"
    svc.mark_missed("lip_pop")
    svc.drain()
    ms = sorted(metas(tmp_path), key=lambda m: m["id"])
    sound, speech, missed = ms
    assert missed["linked_clip"] == sound["id"] and sound["intended"] == "lip_pop"
    assert speech["intended"] is None and missed["fired"] == []


def test_unsent_samples_never_push_out_named_clips_at_the_cap(clips, tmp_path):
    svc = make_service(clips, tmp_path, max_clips=3, auto_sample=1.0)
    play(svc, click_audio(2.0, 1.0))
    svc.mark_missed("lip_pop")
    svc.drain()
    for _ in range(6):
        sound_event(svc, {"background_noise_talking": 0.9})  # samples, never sent
    ms = metas(tmp_path)
    assert len(ms) <= 3 and any(m["kind"] == "missed" for m in ms)


def test_near_misses_go_before_plain_clips_but_after_named_ones(clips, tmp_path):
    svc = make_service(clips, tmp_path, max_clips=2)
    play(svc, click_audio(2.0, 1.0))
    svc.mark_missed("lip_pop")
    sound_event(svc, {"lip_pop": 0.4})
    sound_event(svc, {"background_noise_talking": 0.9})
    sound_event(svc, {"background_noise_talking": 0.9})
    kinds = sorted((m["kind"], m["near_miss"]) for m in metas(tmp_path))
    assert kinds == [("auto", True), ("missed", False)]


def test_unnamed_missed_still_skips_the_speech_event(clips, tmp_path):
    svc = make_service(clips, tmp_path)
    play(svc, np.zeros(SR, dtype=np.float32))
    sound_event(svc, {"hiss_sound": 0.5, "background_noise_talking": 0.4})
    sound_event(svc, {"background_noise_talking": 0.999}, fired={"suppress_clicks"})
    svc.mark_missed(None)
    svc.drain()
    sound, speech, missed = sorted(metas(tmp_path), key=lambda m: m["id"])
    assert missed["linked_clip"] == sound["id"]


def test_missed_prefers_the_event_for_the_named_sound_over_a_newer_one(clips, tmp_path):
    svc = make_service(clips, tmp_path)
    play(svc, np.zeros(SR, dtype=np.float32))
    sound_event(svc, {"lip_pop": 0.5, "silence": 0.4})
    sound_event(svc, {"hiss_sound": 0.6, "silence": 0.3})
    svc.mark_missed("lip_pop")
    svc.drain()
    older, newer, missed = sorted(metas(tmp_path), key=lambda m: m["id"])
    assert missed["linked_clip"] == older["id"] and newer["intended"] is None


def test_a_near_miss_is_pruned_before_an_older_named_clip(clips, tmp_path):
    svc = make_service(clips, tmp_path, max_clips=1)
    play(svc, click_audio(2.0, 1.0))
    svc.mark_missed("lip_pop")
    svc.drain()
    sound_event(svc, {"lip_pop": 0.4})
    (m,) = metas(tmp_path)
    assert m["kind"] == "missed"
