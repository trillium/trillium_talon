"""Keeps an injected phone utterance out of Talon's audio recordings while `speech.record_all` is on.

Pure Python (no `talon` import). With `speech.record_all` on, Talon's recorder writes a `.flac` per
phrase from the audio the phrase event carries (`samples`). For an injected emission those samples are
the zeros `PhoneReceiver` feeds the engine in place of microphone audio, so the file would be
silence. `Unrecorded.window()` marks the span of one injected `_on_audio_frame` call, and
`on_pre_phrase`, registered on `speech_system` as a `pre:phrase` listener, removes `samples` and
`wav` from any phrase event dispatched inside that span. The recorder then finds no audio and writes
none, as for a phrase run with `mimic`; the command itself runs as usual.

Two facts about Talon make this hold, both observed rather than documented (docs/phone-receiver.md
has the runs):
- the engine dispatches the phrase before `_on_audio_frame` returns (the injected command has
  already run when the call returns), so the event arrives inside the window;
- every `pre:phrase`, `phrase` and `post:phrase` listener gets the same dict, so a key removed in
  `pre:phrase` is gone when the recorder reads it in `post:phrase`.

The window is a count, not per thread, so it holds whichever thread the engine dispatches on.
`PhoneReceiver` opens it inside the engine lock, which keeps microphone frames out of the engine
meanwhile; a microphone phrase dispatched inside the window anyway would lose its audio too, which
costs one recording and never adds a silent one.

`ready` is the glue's answer to "is the strip in place?": the gate lets an emission through under
`speech.record_all` only while it says yes, and refuses with `record_all_on` otherwise.
"""

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

AUDIO_KEYS = ("samples", "wav")


class Unrecorded:
    def __init__(self, ready: Callable[[], bool] | None = None):
        self._ready = ready
        self._lock = threading.Lock()
        self._open = 0
        # phrase events whose audio was removed, for the lab and the tests
        self.stripped = 0

    def ready(self) -> bool:
        """True when an injected phrase would reach the recorder without audio."""
        if self._ready is None:
            return False
        try:
            return bool(self._ready())
        except Exception:  # noqa: BLE001 - unknown is not ready: refuse
            return False

    @contextmanager
    def window(self) -> Iterator[None]:
        with self._lock:
            self._open += 1
        try:
            yield
        finally:
            with self._lock:
                self._open -= 1

    def is_open(self) -> bool:
        return self._open > 0

    def on_pre_phrase(self, j: Any) -> None:
        if not self._open:
            return
        found = False
        for key in AUDIO_KEYS:
            if key in j:
                del j[key]
                found = True
        if found:
            with self._lock:
                self.stripped += 1
