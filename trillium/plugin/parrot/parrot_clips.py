"""Keep the mouth sounds the parrot model heard, or missed.

No Talon imports, so it is unit-testable (see docs/parrot-clips.md).

Audio path rules (Talon must not degrade):
- The audio callback only copies frames into a preallocated RAM ring and runs a
  tiny event state machine. No file IO, no segmentation, no growing buffers.
- Everything else (wav/JSON writes, onset/offset segmentation, pruning) runs on
  ONE background thread fed by a small bounded queue. A full queue drops the
  save; the audio path never blocks.
- Failures are logged, never raised into Talon.
"""

import contextlib
import json
import logging
import os
import queue
import threading
import time
import wave
import zlib
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Optional

import numpy as np

log = logging.getLogger("parrot_clips")

AUTO_DIR = "_auto"  # event clips the captain has not labeled
SOURCE_DIR = "_source"  # untouched source windows, mirrors the sound folders
META_DIR = "_meta"  # sidecar JSON, one per clip
UNLABELED = "unlabeled"
TEACH_DIR = "teach"  # sounds made during "parrot teach new", one folder per batch
PRACTICE_DIR = "practice"  # "parrot practice <sound>", one folder per batch, so a batch can be discarded
OUTBOX_DIR = "_outbox"  # records sent without audio, kept apart so the clip caps cannot drop them unsent
NEAR_MISS_PROBABILITY = 0.2
SUPPRESS_PATTERN = (
    "suppress_clicks"  # the one pattern that is not a command: it fires on talking
)
FIRED_AUDIO_PER_DAY = 30  # per pattern; later fires reach the trainer as a sidecar alone, so its count stays exact
EVENT_PAD_MS = 30  # room each side of a sound event in a clip


class AudioRing:
    """Fixed-size int16 ring. One writer (the audio callback), no locks."""

    def __init__(self, sample_rate: int = 16000, seconds: float = 5.0):
        self.sample_rate = int(sample_rate)
        self.capacity = int(self.sample_rate * seconds)
        self.buf = np.zeros(self.capacity, dtype=np.int16)
        self._scratch = np.zeros(self.capacity, dtype=np.float32)
        self.total = 0  # samples ever written; position = total % capacity
        self.last_n = (
            0  # size of the newest chunk: an event is only known at a chunk's end
        )

    def write(self, chunk: np.ndarray) -> None:
        """Copy a chunk in. Float chunks are taken as [-1, 1] and scaled."""
        if chunk.ndim > 1:
            chunk = chunk[:, 0]
        n = chunk.shape[0]
        if n == 0:
            return
        if n > self.capacity:
            self.total += n - self.capacity  # keep sample positions honest
            chunk = chunk[-self.capacity :]
            n = self.capacity
        pos = self.total % self.capacity
        first = min(n, self.capacity - pos)
        if chunk.dtype.kind == "f":
            s = self._scratch[:n]
            np.multiply(chunk, 32767.0, out=s, casting="unsafe")
            np.clip(s, -32768.0, 32767.0, out=s)
            self.buf[pos : pos + first] = s[:first]
            if first < n:
                self.buf[: n - first] = s[first:]
        else:
            self.buf[pos : pos + first] = chunk[:first]
            if first < n:
                self.buf[: n - first] = chunk[first:]
        self.total += n
        self.last_n = n

    def snapshot(self, end_sample: int, length: int):
        """Copy up to `length` samples ending at `end_sample`.

        Returns (samples, start_sample). Samples the writer overwrote while we
        copied are trimmed away, so a returned clip is never torn.
        """
        w0 = self.total
        copy = self.buf.copy()
        w1 = self.total
        end = min(end_sample, w0)
        oldest = max(0, w1 - self.capacity)  # first sample still intact
        start = max(end - length, oldest, 0)
        if end <= start:
            return np.zeros(0, dtype=np.int16), start
        out = np.empty(end - start, dtype=np.int16)
        out[:] = copy[np.arange(start, end) % self.capacity]
        return out, start

    def clear(self) -> None:
        self.total = 0


def find_segments(
    pcm: np.ndarray,
    sample_rate: int,
    frame_ms: int = 10,
    merge_gap_ms: int = 80,
    pad_ms: int = 30,
    min_ms: int = 10,
) -> list[dict]:
    """Energy onset/offset candidates, loudest first.

    Returns dicts {start_ms, end_ms, peak}. The noise floor is a low percentile
    of frame RMS, so steady hum is not a segment; a segment must also reach a
    fraction of the loudest frame.
    """
    hop = max(1, sample_rate * frame_ms // 1000)
    n = pcm.shape[0] // hop
    if n < 2:
        return []
    x = pcm[: n * hop].astype(np.float32).reshape(n, hop)
    rms = np.sqrt((x * x).mean(axis=1))
    peak = float(rms.max())
    if peak < 200.0:  # near digital silence
        return []
    floor = float(np.percentile(rms, 20))
    thresh = max(floor * 4.0, peak * 0.15, 100.0)
    above = rms >= thresh
    runs: list[list[int]] = []
    for i, a in enumerate(above):
        if a:
            if runs and i - runs[-1][1] <= max(1, merge_gap_ms // frame_ms):
                runs[-1][1] = i
            else:
                runs.append([i, i])
    pad = pad_ms // frame_ms
    total_ms = pcm.shape[0] * 1000 // sample_rate
    out = []
    for a, b in runs:
        if (b - a + 1) * frame_ms < min_ms:
            continue
        out.append(
            {
                "start_ms": max(0, (a - pad) * frame_ms),
                "end_ms": min(total_ms, (b + 1 + pad) * frame_ms),
                "peak": round(float(rms[a : b + 1].max()), 1),
            }
        )
    out.sort(key=lambda s: -s["peak"])
    return out


def _write_wav(path: Path, pcm: np.ndarray, sample_rate: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm.astype("<i2").tobytes())
    os.replace(tmp, path)


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True))
    os.replace(tmp, path)


def top3(classes: Optional[dict]) -> list[dict]:
    if not classes:
        return []
    ranked = sorted(classes.items(), key=lambda kv: -kv[1])[:3]
    return [{"label": k, "probability": round(float(v), 4)} for k, v in ranked]


def is_command_label(label: Optional[str]) -> bool:
    """A model label that is a sound the captain triggers things with."""
    return (
        bool(label) and label != "silence" and not label.startswith("background_noise")
    )


def top_label(classes: Optional[dict]) -> Optional[str]:
    if not classes:
        return None
    return max(classes.items(), key=lambda kv: kv[1])[0]


def heard_command(frame, wanted: Optional[str] = None) -> bool:
    """Did the model half-hear a command sound (or `wanted`) in this event's loudest frame?"""
    classes = getattr(frame, "classes", None) or {}
    return any(
        is_command_label(k)
        and v >= NEAR_MISS_PROBABILITY
        and (wanted is None or k == wanted)
        for k, v in classes.items()
    )


def is_near_miss(probs: list, fired, suppressed: dict) -> bool:
    """A command sound the model half-heard and nothing fired for.

    Talon lists every throttled trigger in `suppressed`, including while the model hears
    talking, so `suppressed` alone says nothing; it only counts when the top label is a command.
    """
    if fired:
        return False
    if any(
        is_command_label(p["label"]) and p["probability"] >= NEAR_MISS_PROBABILITY
        for p in probs
    ):
        return True
    return bool(suppressed) and bool(probs) and is_command_label(probs[0]["label"])


def in_sample(ident: str, rate: float) -> bool:
    """Deterministic pick of `rate` of the clips, so a restart never resends a different set."""
    if rate <= 0:
        return False
    return zlib.crc32(ident.encode()) % 10000 < rate * 10000


def prune_rank(meta: dict) -> int:
    """Over a cap the oldest go first within a rank: plain auto clips (including unsent samples,
    which are replaceable), then near-misses, then everything the captain named or flagged
    (missed, teach, intended, false fire)."""
    if meta.get("kind") != "auto" or meta.get("intended") or meta.get("false_fire"):
        return 2
    return 1 if meta.get("near_miss") else 0


class ClipStore:
    """Worker-side: writes clips and sidecars, prunes by age / count / MB.

    Pruning works from an in-memory index of every clip (rank, sidecar mtime, bytes, files),
    filled by one scan of _meta the first time it prunes and kept current by save() and
    update_meta(), so a save at the 2,000-clip cap opens no other sidecar. Nothing else may
    write _meta while a store is in use: the index would not see it.
    """

    def __init__(self, root: Path, max_mb: float, max_age_days: float, max_clips: int):
        # Worker and sender both rewrite sidecars; the lock also guards _index.
        self._meta_lock = threading.Lock()
        self.root = Path(root)
        self._index: Optional[dict] = None  # ident -> (rank, mtime, size, files)
        self.set_caps(max_mb, max_age_days, max_clips)

    def set_caps(self, max_mb: float, max_age_days: float, max_clips: int) -> None:
        self.max_bytes = int(max_mb * 1024 * 1024)
        self.max_age_s = max_age_days * 86400
        self.max_clips = max_clips

    def _row(self, mp: Path, meta: dict) -> tuple:
        """Raises OSError when the sidecar itself is gone."""
        files = [mp] + [
            self.root / meta[k] for k in ("source_wav", "segment_wav") if meta.get(k)
        ]
        size = 0
        for f in files:
            with contextlib.suppress(OSError):
                size += f.stat().st_size
        return (prune_rank(meta), mp.stat().st_mtime, size, files)

    def _scan(self) -> dict:
        index = {}
        meta_dir = self.root / META_DIR
        for mp in meta_dir.glob("*.json") if meta_dir.is_dir() else []:
            try:
                index[mp.stem] = self._row(mp, json.loads(mp.read_text()))
            except (OSError, ValueError):
                continue
        return index

    def _note(self, ident: str, meta: dict) -> None:
        """Bring the index up to date with a sidecar just written. Caller holds _meta_lock."""
        if self._index is None:
            return  # the first prune's scan will read it from disk
        with contextlib.suppress(OSError):
            self._index[ident] = self._row(self.root / META_DIR / f"{ident}.json", meta)

    def save(self, job: dict, pcm: np.ndarray, sr: int, ident: str) -> dict:
        kind = job["kind"]
        sound = job.get("intended") or UNLABELED
        if kind == "auto":
            folder = AUTO_DIR
        elif kind == "teach":
            folder = f"{TEACH_DIR}/{job['batch']}"
        elif kind == "practice":
            folder = f"{PRACTICE_DIR}/{job['batch']}"
        else:
            folder = sound
        source_rel = f"{SOURCE_DIR}/{folder}/{ident}.wav"
        _write_wav(self.root / source_rel, pcm, sr)

        cands = find_segments(pcm, sr)
        best = cands[0] if cands else None
        segment_from = "energy"
        if job.get(
            "event_ms"
        ):  # the sound event the captain meant, not the loudest run
            best = {"start_ms": job["event_ms"][0], "end_ms": job["event_ms"][1]}
            segment_from = "event"
        segment_rel = None
        if best:
            a = best["start_ms"] * sr // 1000
            b = best["end_ms"] * sr // 1000
            segment_rel = f"{folder}/{ident}.wav"
            _write_wav(self.root / segment_rel, pcm[a:b], sr)

        peak_frame = job.get("peak_frame")
        classes = getattr(peak_frame, "classes", None)
        probs = top3(classes)
        fired = sorted(job.get("fired", ()))
        suppressed = job.get("suppressed", {})
        near_miss = kind == "auto" and is_near_miss(probs, fired, suppressed)
        upload = {"missed": "missed", "teach": "teach", "practice": "practice"}.get(
            kind
        )
        sidecar_only = False
        commands = [name for name in fired if name != SUPPRESS_PATTERN]
        if kind == "auto":
            if near_miss:
                upload = "near_miss"
            elif commands:
                upload = "fired"
                sidecar_only = not self._take_fired_audio(commands, job["wall_time"])
            elif not fired and in_sample(ident, job.get("auto_sample", 0.0)):
                upload = (
                    "sample"  # the everyday negative pool: talking, typing, room noise
                )
        meta = {
            "id": ident,
            "kind": kind,
            "timestamp": job["wall_time"],
            "sample_rate": sr,
            "duration_ms": pcm.shape[0] * 1000 // sr,
            "source_wav": source_rel,
            "segment_wav": segment_rel,
            "segment_from": segment_from if best else None,
            "start_ms": best["start_ms"] if best else None,
            "end_ms": best["end_ms"] if best else None,
            "candidates": cands,
            "confirmed": False,
            "label": None if kind == "auto" else sound,
            "intended": job.get("intended"),
            "intended_but_missed": bool(job.get("intended_but_missed")),
            "detected_label": probs[0]["label"] if probs else None,
            "probabilities": probs,
            "power": round(float(getattr(peak_frame, "power", 0.0)), 2),
            "fired": fired,
            "suppressed": suppressed,
            "linked_clip": job.get("linked_clip"),
            "near_miss": near_miss,
            "batch": job.get("batch"),
            "upload": upload,  # why the sender sends it; None = stays on this Mac
        }
        if sidecar_only:
            meta["sidecar_only"] = True
        if job.get("discarded"):
            meta.update(discarded=True, upload=None)
        with self._meta_lock:
            _write_json(self.root / META_DIR / f"{ident}.json", meta)
            self._note(ident, meta)
        if sidecar_only:
            self._hold(meta)
        return meta

    def _take_fired_audio(self, patterns: list, wall: float) -> bool:
        """Count this clip against today's audio allowance; False when a pattern has used its share.

        The tally is its own file because pruning deletes clips long before the day is over.
        """
        path = self.root / "_fired_audio.json"
        day = datetime.fromtimestamp(wall).strftime("%Y-%m-%d")
        try:
            tally = json.loads(path.read_text())
        except (OSError, ValueError):
            tally = {}
        if tally.get("day") != day:
            tally = {"day": day, "counts": {}}
            self._prune_outbox(wall)
        counts = tally["counts"]
        if any(counts.get(name, 0) >= FIRED_AUDIO_PER_DAY for name in patterns):
            return False
        for name in patterns:
            counts[name] = counts.get(name, 0) + 1
        _write_json(path, tally)
        return True

    def _hold(self, record: dict) -> None:
        """Queue a record that goes without audio, until the trainer says it takes those."""
        _write_json(self.root / OUTBOX_DIR / f"{record['id']}.json", record)

    def _prune_outbox(self, now: float) -> None:
        for p in (self.root / OUTBOX_DIR).glob("*.json"):
            with contextlib.suppress(OSError):
                if now - p.stat().st_mtime > self.max_age_s:
                    p.unlink()

    def discard_batch(self, batch: str, sound: str, wall: float) -> None:
        """Mark a practice batch as not to be used, here and in a record for the trainer."""
        meta_dir = self.root / META_DIR
        for mp in meta_dir.glob("*.json") if meta_dir.is_dir() else []:
            try:
                meta = json.loads(mp.read_text())
            except (OSError, ValueError):
                continue
            if meta.get("batch") == batch:
                self.update_meta(meta["id"], discarded=True)
        self._hold(
            {
                "id": f"{batch}-discard",
                "kind": "discard",
                "batch": batch,
                "intended": sound,
                "timestamp": wall,
                # the fields the trainer requires of every sidecar
                "power": 0,
                "probabilities": [],
                "fired": [],
            }
        )

    def _update_meta(self, ident: str, **fields) -> None:
        p = self.root / META_DIR / f"{ident}.json"
        try:
            data = json.loads(p.read_text())
        except (OSError, ValueError):
            return
        data.update(fields)
        _write_json(p, data)
        self._note(ident, data)

    def update_meta(self, ident: str, **fields) -> None:
        with self._meta_lock:
            self._update_meta(ident, **fields)

    def prune(self, now: Optional[float] = None) -> int:
        """Delete oldest clips (auto first) until under every cap. Returns count."""
        now = time.time() if now is None else now
        # Held throughout, so the sender cannot rewrite a sidecar this pass is deleting.
        with self._meta_lock:
            if self._index is None:
                self._index = self._scan()
            index = self._index
            rows = sorted(index.items(), key=lambda kv: (kv[1][0], kv[1][1]))
            total = sum(row[2] for _ident, row in rows)
            count = len(rows)
            removed = 0
            for ident, (_rank, mtime, size, files) in rows:
                too_old = now - mtime > self.max_age_s
                if not (too_old or total > self.max_bytes or count > self.max_clips):
                    continue
                for f in files:
                    with contextlib.suppress(OSError):
                        f.unlink()
                del index[ident]
                total -= size
                count -= 1
                removed += 1
            return removed


class ClipService:
    """Callback-side state machine plus the single background worker."""

    PRE_S = 0.3  # audio kept before an event starts
    EVENT_S = 1.0  # total auto clip length
    QUIET_S = 0.3  # silence that closes an event

    def __init__(self, clock=time.perf_counter, wall=time.time):
        self._clock = clock
        self._wall = wall
        self.enabled = False
        self.ring: Optional[AudioRing] = None
        self.store: Optional[ClipStore] = None
        self.power_floor = 20.0
        self.missed_seconds = 5.0
        self.queue: queue.Queue = queue.Queue(maxsize=8)
        self.dropped = 0
        self.saved = 0
        self._worker: Optional[threading.Thread] = None
        # event state (callback thread only)
        self._ev_open = False
        self._ev_start_sample = 0
        self._ev_start_t = 0.0
        self._ev_last_loud_t = 0.0
        self._ev_peak_power = -1.0
        self._ev_peak_frame = None
        self._ev_fired: set = set()
        self._ev_fired_order: list = []  # patterns in the order they first fired
        self._ev_suppressed: dict = {}
        self._ev_seq = 0  # numbers events so a later voice command can name one
        self._ev_first_sample = 0  # start of the chunk the event opened in
        self._ev_last_loud_sample = 0
        self._ev_batch: Optional[str] = None
        self._ev_sound: Optional[str] = None  # set only in a practice batch
        self.last_fired: Optional[dict] = (
            None  # {"seq", "pattern"}; replaced whole, read by "parrot wrong"
        )
        self.auto_sample = 0.0
        self.teach_seconds = 60.0
        self._teach_until = 0.0
        self._teach_batch: Optional[str] = None
        self._teach_sound: Optional[str] = None
        self.last_practice: Optional[tuple] = None  # (batch, sound)
        self.practice_counts: dict = {}  # batch -> clips saved, written by the worker
        self._discarded: set = set()
        self.sender = None
        self.sender_factory = None  # tests swap in a fake; default is ClipSender
        self._clip_by_seq: dict = {}  # fired event -> saved clip id; outlives _recent
        self._pending_wrong: dict = {}  # seq -> pattern, for "parrot wrong" said before the clip was saved
        # worker-side memory of recent auto clips, for linking
        self._recent = deque(maxlen=16)
        self._last_ident_ms = 0

    # ---- configuration (main thread) ----
    def configure(
        self,
        *,
        enabled: bool,
        root: str,
        sample_rate: int = 16000,
        buffer_seconds: float = 5.0,
        power_floor: float = 20.0,
        max_mb: float = 200.0,
        max_age_days: float = 30.0,
        max_clips: int = 2000,
        missed_seconds: float = 5.0,
        trainer_url: str = "",
        token_file: str = "",
        auto_sample: float = 0.0,
        teach_seconds: float = 60.0,
    ) -> None:
        self.power_floor = float(power_floor)
        self.auto_sample = max(0.0, min(1.0, float(auto_sample)))
        self.teach_seconds = float(teach_seconds)
        self.missed_seconds = min(float(missed_seconds), float(buffer_seconds))
        if not enabled:
            self.enabled = False
            self.ring = None  # RAM released; the kill switch also forgets audio
            self._teach_until = 0.0  # turning back on must not resume a batch
            self._stop_sender()
            return
        if (
            self.ring is None
            or self.ring.sample_rate != sample_rate
            or self.ring.capacity != int(sample_rate * buffer_seconds)
        ):
            self.ring = AudioRing(sample_rate, buffer_seconds)
        root_path = Path(root).expanduser()
        if self.store is not None and self.store.root == root_path:
            # A second store over the same folder would scan it again, and an index scanned
            # while the worker is still saving through the old store can miss that clip.
            self.store.set_caps(max_mb, max_age_days, max_clips)
        else:
            self.store = ClipStore(root_path, max_mb, max_age_days, max_clips)
        self._ensure_worker()
        self._configure_sender(trainer_url, token_file)
        self.enabled = True

    def _stop_sender(self) -> None:
        if self.sender is not None:
            self.sender.stop()
            self.sender = None

    def _configure_sender(self, trainer_url: str, token_file: str) -> None:
        """Start, replace or stop the uploader. No URL means nothing leaves this Mac."""
        cur = self.sender
        want = (trainer_url or "").strip()
        if cur is not None and cur.url == want and cur.token_file == token_file:
            cur.store = self.store  # new only when the clip folder changed
            return
        self._stop_sender()
        if want:
            factory = self.sender_factory
            if factory is None:
                from .parrot_clips_send import ClipSender as factory
            self.sender = factory(self.store, want, token_file)
            self.sender.start()

    def _ensure_worker(self) -> None:
        if self._worker and self._worker.is_alive():
            return
        self._worker = threading.Thread(
            target=self._run, name="parrot-clips", daemon=True
        )
        self._worker.start()

    # ---- audio callback path: cheap, no IO, never raises ----
    def feed(self, chunk: np.ndarray) -> None:
        ring = self.ring
        if not self.enabled or ring is None:
            return
        try:
            ring.write(chunk)
        except Exception:
            log.exception("parrot_clips: feed failed")

    def tick(self, power: float) -> None:
        """Call once per audio frame (ParrotDelegate.power_threshold)."""
        ring = self.ring
        if not self.enabled or ring is None:
            return
        try:
            now = self._clock()
            if power >= self.power_floor:
                if not self._ev_open:
                    self._ev_open = True
                    self._ev_start_t = now
                    self._ev_start_sample = ring.total
                    self._ev_peak_power = -1.0
                    self._ev_peak_frame = None
                    self._ev_fired = set()
                    self._ev_fired_order = []
                    self._ev_suppressed = {}
                    self._ev_seq += 1
                    self._ev_first_sample = ring.total - ring.last_n
                    teaching = now < self._teach_until
                    self._ev_batch = self._teach_batch if teaching else None
                    self._ev_sound = self._teach_sound if teaching else None
                self._ev_last_loud_t = now
                self._ev_last_loud_sample = ring.total
            if self._ev_open:
                age = now - self._ev_start_t
                quiet = now - self._ev_last_loud_t
                if (
                    age >= self.EVENT_S - self.PRE_S
                    and (quiet >= self.QUIET_S or power < self.power_floor)
                    # a long sound: cut it off
                    or age >= 2 * self.EVENT_S
                ):
                    self._close_event(ring)
        except Exception:
            log.exception("parrot_clips: tick failed")

    def frame(self, frame, active: set, pattern_probe=None) -> None:
        """Call from pattern_match for frames at/above the model silence gate."""
        if not self.enabled or not self._ev_open:
            return
        try:
            if active:
                # Talking fires suppress_clicks, so the spoken "parrot wrong" would otherwise
                # replace the sound it is about. Only fires on a command sound are candidates.
                command = is_command_label(top_label(getattr(frame, "classes", None)))
                for name in sorted(active - self._ev_fired):
                    if command:
                        self._ev_fired_order.append(name)
                self._ev_fired.update(active)
                if command and self._ev_fired_order:
                    self.last_fired = {
                        "seq": self._ev_seq,
                        "pattern": self._ev_fired_order[-1],
                    }
            if frame.power > self._ev_peak_power:
                self._ev_peak_power = frame.power
                self._ev_peak_frame = frame
                if pattern_probe is not None:
                    self._ev_suppressed = pattern_probe(frame, active)
        except Exception:
            log.exception("parrot_clips: frame failed")

    def _close_event(self, ring: AudioRing) -> None:
        self._ev_open = False
        end = self._ev_start_sample + int(
            (self.EVENT_S - self.PRE_S) * ring.sample_rate
        )
        batch, sound = self._ev_batch, self._ev_sound
        if sound and SUPPRESS_PATTERN in self._ev_fired:
            batch = sound = None  # talking: an ordinary clip, not a labeled one
        kind = "auto" if not batch else "practice" if sound else "teach"
        job = {
            "kind": kind,
            "batch": batch,
            "intended": sound,
            "seq": self._ev_seq,
            "ev_start": self._ev_first_sample,
            "ev_end": self._ev_last_loud_sample,
            "auto_sample": self.auto_sample,
            "end_sample": min(end, ring.total),
            "length": int(self.EVENT_S * ring.sample_rate),
            "wall_time": self._wall(),
            "peak_frame": self._ev_peak_frame,
            "fired": set(self._ev_fired),
            "suppressed": dict(self._ev_suppressed),
        }
        self._submit(job)

    def _submit(self, job: dict) -> bool:
        try:
            self.queue.put_nowait(job)
            return True
        except queue.Full:
            self.dropped += 1
            return False

    # ---- voice command (main thread) ----
    def mark_missed(self, sound: Optional[str]) -> bool:
        """'parrot missed [sound]': keep the last few seconds from RAM."""
        ring = self.ring
        if not self.enabled or ring is None or ring.total == 0:
            return False
        return self._submit(
            {
                "kind": "missed",
                "intended": sound or None,
                "intended_but_missed": True,
                "end_sample": ring.total,
                "length": int(self.missed_seconds * ring.sample_rate),
                "wall_time": self._wall(),
            }
        )

    def mark_wrong(self) -> Optional[str]:
        """'parrot wrong': the last sound that fired should not have. Returns its pattern name."""
        last = self.last_fired
        if not self.enabled or last is None:
            return None
        if not self._submit({"kind": "wrong", **last}):
            return None
        return last["pattern"]

    def start_teach(self) -> bool:
        """'parrot teach new': every sound in the next teach_seconds is one unnamed batch."""
        if not self.enabled:
            return False
        self._start_batch("batch", None)
        return True

    def _start_batch(self, prefix: str, sound: Optional[str]) -> str:
        stamp = datetime.fromtimestamp(self._wall()).strftime("%Y%m%d-%H%M%S")
        self._teach_batch = f"{prefix}-{stamp}"
        self._teach_sound = sound
        self._teach_until = self._clock() + self.teach_seconds
        return self._teach_batch

    def start_practice(self, sound: str) -> Optional[str]:
        """'parrot practice <sound>': a teach batch whose label is already known. Returns its id."""
        if not self.enabled:
            return None
        batch = self._start_batch("practice", sound)
        self.last_practice = (batch, sound)
        return batch

    def stop_practice(self) -> Optional[tuple]:
        """End the running practice batch. Returns (batch, sound), None when none is running."""
        if not self._teach_sound or self._clock() >= self._teach_until:
            return None
        self._teach_until = 0.0
        self._ev_batch = self._ev_sound = None  # an open event is the command itself
        return self.last_practice

    def discard_practice(self) -> Optional[tuple]:
        """Mark the last practice batch as not to be used. Returns (batch, sound)."""
        last = self.last_practice
        if not self.enabled or last is None:
            return None
        self.stop_practice()
        batch, sound = last
        job = {"kind": "discard", "batch": batch, "intended": sound}
        if not self._submit({**job, "wall_time": self._wall()}):
            return None
        self._discarded.add(batch)
        self.last_practice = None
        return last

    # ---- worker thread ----
    def _run(self) -> None:
        while True:
            job = self.queue.get()
            if job is None:
                return
            try:
                self._process(job)
            except Exception:
                log.exception("parrot_clips: save failed")
            finally:
                self.queue.task_done()

    def _ident(self, wall: float) -> str:
        ms = int(wall * 1000)
        if ms <= self._last_ident_ms:
            ms = self._last_ident_ms + 1
        self._last_ident_ms = ms
        return (
            datetime.fromtimestamp(ms / 1000).strftime("%Y%m%d-%H%M%S-")
            + f"{ms % 1000:03d}"
        )

    def _process(self, job: dict) -> None:
        ring, store = self.ring, self.store
        if ring is None or store is None:
            return None
        if job["kind"] == "wrong":
            self._apply_wrong(job["seq"], job["pattern"])
            return None
        if job["kind"] == "discard":
            store.discard_batch(job["batch"], job["intended"], job["wall_time"])
            if self.sender is not None:
                self.sender.wake()
            return None
        pcm, start = ring.snapshot(job["end_sample"], job["length"])
        if pcm.shape[0] == 0:
            return None
        ident = self._ident(job["wall_time"])
        job = dict(job)
        job["auto_sample"] = self.auto_sample
        job["discarded"] = job.get("batch") in self._discarded
        end = start + pcm.shape[0]
        sr = ring.sample_rate
        if job["kind"] == "missed":
            # The sound event that overlaps the window is what was meant; its span, not the
            # loudest run, becomes the clip's start_ms/end_ms.
            # The spoken "parrot missed" is itself a recent overlapping event, so only an
            # event where the model half-heard a command sound counts; the named sound wins.
            overlapping = [
                r
                for r in reversed(self._recent)
                if r["ev_start"] < end
                and start < r["ev_end"]
                and heard_command(r["peak_frame"])
            ]
            wanted = job.get("intended")
            overlapping.sort(
                key=lambda r: not (wanted and heard_command(r["peak_frame"], wanted))
            )
            if overlapping:
                rec = overlapping[0]
                job["linked_clip"] = rec["id"]
                job["peak_frame"] = rec["peak_frame"]
                job["fired"] = rec["fired"]
                job["suppressed"] = rec["suppressed"]
                a = max(rec["ev_start"], start) - start
                b = min(rec["ev_end"], end) - start
                pad = EVENT_PAD_MS * sr // 1000
                total_ms = pcm.shape[0] * 1000 // sr
                job["event_ms"] = (
                    max(0, (a - pad) * 1000 // sr),
                    min(total_ms, (b + pad) * 1000 // sr),
                )
                store.update_meta(
                    rec["id"],
                    intended=job["intended"],
                    intended_but_missed=True,
                    linked_clip=ident,
                )
        meta = store.save(job, pcm, sr, ident)
        if job["kind"] == "practice":
            batch = job["batch"]
            self.practice_counts[batch] = self.practice_counts.get(batch, 0) + 1
        if job["kind"] in ("auto", "teach", "practice"):
            self._recent.append(
                {
                    "id": ident,
                    "seq": job.get("seq"),
                    "start": start,
                    "end": end,
                    "ev_start": job.get("ev_start", start),
                    "ev_end": job.get("ev_end", end),
                    "peak_frame": job.get("peak_frame"),
                    "fired": job.get("fired", set()),
                    "suppressed": job.get("suppressed", {}),
                }
            )
            self._clip_by_seq[job.get("seq")] = ident
            if len(self._clip_by_seq) > 64:
                self._clip_by_seq.pop(next(iter(self._clip_by_seq)))
            pattern = self._pending_wrong.pop(job.get("seq"), None)
            if pattern:
                self._apply_wrong(job["seq"], pattern)
        self.saved += 1
        store.prune()
        if self.sender is not None and meta.get("upload"):
            self.sender.enqueue(ident)
        return meta

    def _apply_wrong(self, seq: int, pattern: str) -> None:
        """Flag the clip of event `seq` as a false fire of `pattern`, and queue its upload."""
        store = self.store
        ident = self._clip_by_seq.get(seq)
        if ident is not None:
            store.update_meta(ident, false_fire=pattern)
            if self.sender is not None:
                self.sender.enqueue(ident)
            return
        self._pending_wrong[seq] = (
            pattern  # its event is still open or its clip is queued ahead of us
        )
        if len(self._pending_wrong) > 16:
            self._pending_wrong.pop(next(iter(self._pending_wrong)))

    def drain(self, timeout: float = 5.0) -> None:
        """Test helper: wait for the worker to empty its queue."""
        t0 = time.time()
        while time.time() - t0 < timeout and self.queue.unfinished_tasks:
            time.sleep(0.01)


def install_audio_tap(system, service: "ClipService") -> bool:
    """Wrap ParrotSystem.on_audio so raw frames also land in the RAM ring."""
    orig = getattr(system, "on_audio", None)
    if orig is None:
        return False

    def tapped(stream_id, ts, array):
        service.feed(array)
        return orig(stream_id, ts, array)

    tapped._tap_orig = (
        orig  # lets parrot_reload put the original back when this system is retired
    )
    system.on_audio = tapped
    return True


service = ClipService()
