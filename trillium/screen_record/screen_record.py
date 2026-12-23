"""
"record start" / "record stop": record the main screen and the microphone
Talon listens on, then put an MP4 that X accepts on the clipboard.

record_core.Recorder runs ffmpeg as a child process; a 250ms cron tick polls
it only while a recording is running or being saved. Cues: a high bell on
start, a notice on stop, a low bell and a notice naming the file once it is on
the clipboard. See docs/screen-record.md.
"""

import threading
import time
from pathlib import Path

from talon import Module, actions, cron

from ..utils.sound import play
from . import mac_access
from .record_core import Recorder, format_length, format_size, mic_device

mod = Module()

FOLDER = Path.home() / "Movies" / "Talon recordings"
LEVEL = 2  # notify level shared with the other one-line notices
# Absolute: utils/sound.py's own "user/assets/sounds" is relative to Talon's
# working directory (~/.talon), where that folder does not exist.
_SOUNDS = Path(__file__).resolve().parent.parent / "assets" / "sounds"
START_SOUND = str(_SOUNDS / "bike_bell_high.wav")
SAVED_SOUND = str(_SOUNDS / "bike_bell_low.wav")
FAIL_SOUND = str(_SOUNDS / "failure.wav")

_recorder = Recorder(FOLDER)
_lock = (
    threading.Lock()
)  # a spoken command and the cron tick can run on different threads
_job = None


def _notify(message, duration=5):
    print(f"[screen_record] {message}")
    actions.user.notify(message, level=LEVEL, duration=duration)


def _phrase_start():
    """perf_counter time the current command's first word began, else None."""
    try:
        current = actions.core.current_command__unstable()
    except Exception:
        return None
    capture = current[1] if isinstance(current, tuple) and len(current) > 1 else current
    words = getattr(capture, "_unmapped", None) or []
    start = getattr(words[0], "start", None) if words else None
    return float(start) if isinstance(start, (int, float)) and start > 0 else None


def _tick():
    with _lock:
        event = _recorder.tick()
        idle = _recorder.idle
    if event:
        _announce(event)
    if idle:
        _stop_ticking()


def _start_ticking():
    global _job
    if _job is None:
        _job = cron.interval("250ms", _tick)


def _stop_ticking():
    global _job
    if _job is not None:
        cron.cancel(_job)
        _job = None


def _announce(event):
    if event.kind == "saved":
        play(SAVED_SOUND)
        _notify(
            f"Recording copied: {event.path.name} ({format_length(event.seconds)}, {format_size(event.size)}). Paste with Cmd+V.",
            duration=8,
        )
    elif event.kind == "limit":
        _notify(f"Recording stopped at {event.message}. Saving…", duration=0)
    elif event.kind == "fallback":
        _notify(f"Recording: {event.message}.", duration=4)
    else:
        play(FAIL_SOUND)
        kept = f" The capture is kept as {event.path.name}." if event.path else ""
        log = f" (log {event.log})" if event.log else ""
        print(f"[screen_record] failed{log}")
        _notify(f"Recording failed: {event.message}.{kept}", duration=10)


def _allowed():
    """Talon's Screen Recording and Microphone grants; a missing one opens its pane."""
    if not mac_access.screen_allowed():
        mac_access.request_screen()
        mac_access.open_pane(mac_access.SCREEN_PANE)
        _notify(
            f"Recording needs Screen Recording for Talon: {mac_access.SCREEN_SETTING}.",
            duration=12,
        )
        return False
    if not mac_access.mic_allowed():
        mac_access.open_pane(mac_access.MIC_PANE)
        _notify(
            f"Recording needs the microphone for Talon: {mac_access.MIC_SETTING}.",
            duration=12,
        )
        return False
    return True


@mod.action_class
class Actions:
    def screen_record_start():
        """Record the main screen and Talon's microphone until "record stop"."""
        with _lock:
            state = _recorder.state
        if state == "recording":
            _notify('Already recording. Say "record stop".', duration=3)
            return
        if state != "idle":
            _notify("Still saving the last recording.", duration=3)
            return
        if not _allowed():
            play(FAIL_SOUND)
            return
        mic = mic_device(actions.sound.active_microphone())
        with _lock:
            err = _recorder.start(mic)
        if err:
            play(FAIL_SOUND)
            _notify(f"Recording did not start: {err}.", duration=10)
            return
        _start_ticking()
        play(START_SOUND)
        # Bell only: a notice would be filmed in the video's first seconds
        # (Talon draws notices on screen, near its centre on the MacBook).
        print(f"[screen_record] recording screen and mic ({mic})")

    def screen_record_stop():
        """Stop the recording, save an MP4 for X and copy the file to the clipboard."""
        phrase_start = _phrase_start()
        with _lock:
            stopped = _recorder.stop(phrase_start)
        if not stopped:
            _notify("No recording is running.", duration=3)
            return
        _notify("Recording stopped. Saving…", duration=0)
        print(
            f"[screen_record] stop at {time.perf_counter():.2f}, phrase began {phrase_start}"
        )
