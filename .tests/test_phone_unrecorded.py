"""An injected phone phrase runs its command but leaves no audio in Talon's recordings while
`speech.record_all` is on, and a microphone phrase is still recorded.

The fakes copy what was observed of Talon: one dict per phrase goes to every `pre:phrase`,
`phrase` and `post:phrase` listener in turn, inside the engine's `_on_audio_frame` call; the
recorder notes the dict in `pre:phrase` and, in `post:phrase`, writes a `.flac` from its
`samples` (else `wav`) when `speech.record_all` is on, speech is awake and the phrase has words.
(`speech.record_labels` is the glue's concern: it refuses while that is on, see test_phone_listener.)
"""

import threading

import numpy as np
import pytest

from trillium.phone_receiver import wire
from trillium.phone_receiver.live import LiveInstall
from trillium.phone_receiver.unrecorded import Unrecorded

N_PCM = 12981
WORDS = ["page", "down"]


class FakeSpeech:
    def __init__(self):
        self.pre, self.main, self.post = [], [], []

    def dispatch(self, j):
        for group in (self.pre, self.main, self.post):
            for cb in list(group):
                cb(j)


class FakeRecorder:
    def __init__(self, folder, speech, settings):
        self.folder = folder
        self.settings = settings
        self.stack = []
        speech.pre.insert(0, self.stack.append)
        speech.post.insert(0, self.post_phrase)

    def post_phrase(self, _j):
        if self.settings["record_all"] and self.settings["awake"]:
            self.record(self.stack[-1])
        self.stack.pop()

    def record(self, j):
        words = j.get("text")
        if not words:
            return
        name = self.folder / f"{'_'.join(words)}-{len(list(self.folder.iterdir()))}"
        samples, wav = j.get("samples"), j.get("wav")
        if samples:
            np.save(f"{name}.npy", np.asarray(samples, np.float32))
        elif wav:
            (name.parent / f"{name.name}.wav").write_bytes(wav)

    def files(self):
        return sorted(p.name for p in self.folder.iterdir())


class FakeEngine:
    """Decodes everything to WORDS and dispatches inside `_on_audio_frame`, as Talon's does."""

    def __init__(self, speech, on_thread=False):
        self.lock = threading.RLock()
        self.encoder = self.mic = MicEncoder()
        self.speech = speech
        self.on_thread = on_thread
        self.calls = 0
        self.boom = False

    def _on_audio_frame(self, samples, ts=0.0, *, pad=True):
        self.calls += 1
        self.encoder.forward(samples)
        if self.boom:
            raise RuntimeError("decoder fell over")
        j = {
            "phrase": list(WORDS),
            "text": list(WORDS),
            "samples": list(samples),
            "_ts": ts,
        }
        if not self.on_thread:
            self.speech.dispatch(j)
            return
        t = threading.Thread(target=self.speech.dispatch, args=(j,))
        t.start()
        t.join()


class MicEncoder:
    def forward(self, samples):
        return np.zeros((1, 1, wire.frames_for(len(samples)), wire.TOKENS), np.float32)


def emission():
    em = np.random.default_rng(1).normal(0, 5, (wire.frames_for(N_PCM), wire.TOKENS))
    return wire.pack(em.astype(np.float32), N_PCM, 1.0)


def pcm():
    return (
        (np.random.default_rng(2).normal(0, 0.1, N_PCM) * 8000).astype("<i2").tobytes()
    )


def mic_samples():
    return np.random.default_rng(3).normal(0, 0.1, N_PCM).tolist()


class Talon:
    """Speech system, recorder, engine, strip and gate, wired the way the glue wires them."""

    def __init__(self, tmp_path, *, strip=True, on_thread=False):
        self.settings = {"record_all": True, "awake": True}
        self.speech = FakeSpeech()
        self.recorder = FakeRecorder(tmp_path, self.speech, self.settings)
        self.ran = []
        self.speech.main.append(lambda j: self.ran.append(list(j["phrase"])))
        self.unrecorded = Unrecorded(ready=lambda: True)
        if strip:
            self.speech.pre.append(self.unrecorded.on_pre_phrase)
        self.engine = FakeEngine(self.speech, on_thread=on_thread)
        self.install = LiveInstall(
            lambda: self.engine,
            lambda: True,
            lambda: self.settings["record_all"],
            unrecorded=self.unrecorded,
        )


@pytest.fixture
def talon(tmp_path):
    return Talon(tmp_path)


def test_an_injected_emission_runs_its_command_and_writes_no_audio(talon):
    r = talon.install.handle(emission())
    assert r.ok, r
    assert talon.ran == [WORDS]
    assert talon.recorder.files() == []
    assert talon.unrecorded.stripped == 1 and not talon.unrecorded.is_open()


def test_a_microphone_phrase_is_still_recorded_before_and_after_an_injection(talon):
    talon.engine._on_audio_frame(mic_samples(), 2.0)
    assert talon.install.handle(emission()).ok
    talon.engine._on_audio_frame(mic_samples(), 3.0)
    files = talon.recorder.files()
    assert len(files) == 2 and all(f.endswith(".npy") for f in files)
    assert talon.ran == [WORDS] * 3


def test_without_the_strip_the_injection_would_file_a_silent_recording(tmp_path):
    talon = Talon(tmp_path, strip=False)
    assert talon.install.handle(emission()).ok
    (saved,) = tmp_path.iterdir()
    audio = np.load(saved)
    assert len(audio) == N_PCM and not audio.any()  # the zeros fed in place of the mic


def test_a_phrase_dispatched_on_another_thread_inside_the_call_is_stripped(tmp_path):
    talon = Talon(tmp_path, on_thread=True)
    assert talon.install.handle(emission()).ok
    assert talon.ran == [WORDS] and talon.recorder.files() == []


def test_the_strip_removes_a_wav_as_well(tmp_path):
    u = Unrecorded(ready=lambda: True)
    j = {"phrase": WORDS, "samples": [0.0], "wav": b"RIFF"}
    with u.window():
        u.on_pre_phrase(j)
    assert "samples" not in j and "wav" not in j and j["phrase"] == WORDS


def test_outside_the_window_the_strip_leaves_the_event_alone():
    u = Unrecorded(ready=lambda: True)
    j = {"phrase": WORDS, "samples": [0.1]}
    u.on_pre_phrase(j)
    assert j["samples"] == [0.1] and u.stripped == 0


def test_the_window_closes_when_the_engine_raises(talon):
    talon.engine.boom = True
    assert talon.install.handle(emission()).error == "engine_error"
    assert not talon.unrecorded.is_open()
    talon.engine.boom = False
    talon.engine._on_audio_frame(mic_samples(), 2.0)
    assert len(talon.recorder.files()) == 1


def _raises():
    raise RuntimeError("settings gone")


@pytest.mark.parametrize("ready", [lambda: False, _raises, None])
def test_a_strip_that_is_not_ready_refuses_before_anything_runs(tmp_path, ready):
    talon = Talon(tmp_path)
    talon.install = LiveInstall(
        lambda: talon.engine,
        lambda: True,
        lambda: True,
        unrecorded=Unrecorded(ready=ready),
    )
    r = talon.install.handle(emission())
    assert (r.ok, r.error) == (False, "record_all_on")
    assert "recording strip is not in place" in r.detail
    assert talon.engine.calls == 0 and talon.ran == [] and talon.recorder.files() == []


def test_a_gate_without_a_strip_refuses_an_emission_under_record_all(tmp_path):
    talon = Talon(tmp_path)
    install = LiveInstall(lambda: talon.engine, lambda: True, lambda: True)
    r = install.handle(emission())
    assert (r.error, talon.engine.calls) == ("record_all_on", 0)


def test_pcm_is_refused_under_record_all_even_with_the_strip(talon):
    r = talon.install.handle_pcm(pcm(), 1.0)
    assert (r.ok, r.error) == (False, "record_all_on") and "pcm" in r.detail
    assert talon.engine.calls == 0 and talon.recorder.files() == []


def test_with_record_all_off_both_paths_run_and_nothing_is_recorded(talon):
    talon.settings["record_all"] = False
    assert talon.install.handle(emission()).ok
    assert talon.install.handle_pcm(pcm(), 1.0).ok
    assert talon.recorder.files() == [] and talon.ran == [WORDS, WORDS]
