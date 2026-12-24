"""The trainer's retrain signal: ask for it without waiting, and word it for the mode bar and `parrot status`.

No Talon imports. The signal is parrot-trainer's GET /retrain/status, which holds the rules; nothing here decides
whether a sound is due.
"""

import contextlib
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

# parrot-trainer's settings.RETRAIN.compare_clips; the status does not send it
COMPARE_CLIPS = 20
MODEL_READY = "model ready"
FETCH = Path(__file__).resolve().with_name("parrot_retrain_fetch.py")
NO_ANSWER = {"code": 0, "body": {}}
TIMED_OUT = {"code": 0, "body": {}, "timed_out": True}


def python() -> str:
    system = "/usr/bin/python3"
    return system if os.path.exists(system) else shutil.which("python3") or system


class Request:
    """At most one parrot_retrain_fetch.py child at a time, polled by tick(), which never waits on it."""

    def __init__(self, popen=subprocess.Popen, clock=time.monotonic):
        self._popen = popen
        self._clock = clock
        self._current = None  # (child, output path, deadline, done)

    @property
    def busy(self) -> bool:
        return self._current is not None

    def start(self, verb, url, token_file, timeout, done) -> None:
        """`done(answer)` is called from a later tick(), or at once when no child could start."""
        fd, out_path = tempfile.mkstemp(prefix="talon-parrot-", suffix=".json")
        argv = [python(), "-I", str(FETCH), verb, url, token_file, str(timeout)]
        try:
            with os.fdopen(fd, "w") as out:
                child = self._popen(
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=out,
                    stderr=subprocess.DEVNULL,
                )
        except OSError:
            _remove(out_path)
            done(NO_ANSWER)
            return
        # the child's own timeout is per socket read, so a slow trickle is cut off here
        self._current = (child, out_path, self._clock() + timeout + 5, done)

    def tick(self) -> None:
        if self._current is None:
            return
        child, out_path, deadline, done = self._current
        if child.poll() is None:
            if self._clock() < deadline:
                return
            self.cancel()
            done(TIMED_OUT)
            return
        self._current = None
        try:
            answer = json.loads(Path(out_path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            answer = NO_ANSWER
        _remove(out_path)
        done(answer)

    def cancel(self) -> None:
        """Drop the running request without calling its `done`."""
        if self._current is None:
            return
        child, out_path, _, _ = self._current
        self._current = None
        with contextlib.suppress(OSError):
            child.kill()
        child.poll()  # reaps one already gone; subprocess reaps stragglers later
        _remove(out_path)


def _remove(path) -> None:
    with contextlib.suppress(OSError):
        os.unlink(path)


def signal(answer):
    """The status a 200 answer carried, or None: unanswered, refused or not the shape the trainer sends."""
    body = answer.get("body") or {}
    if answer.get("code") != 200:
        return None
    try:
        rows = [
            {
                "sound": str(r["sound"]),
                "labeled_new": int(r["labeled_new"]),
                "attempts": int(r["attempts"]),
                "strong_share": float(r["strong_share"]),
                "retries": int(r["retries"]),
                "due": bool(r["due"]),
                "needs_practice": bool(r["needs_practice"]),
                "why": [str(w["words"]) for w in r["why"]],
            }
            for r in body["sounds"]
        ]
        return {"sounds": rows, "model_ready": bool(body["install_waiting"])}
    except (KeyError, TypeError, ValueError):
        return None


def _name(sound: str, names: dict) -> str:
    return names.get(sound) or sound.replace("_", " ")


def cell_text(status, names: dict) -> str:
    """What the mode bar says: "" when there is nothing to do. `names` maps model labels to spoken names."""
    if status is None:
        return ""
    if status["model_ready"]:
        return MODEL_READY
    due = sorted(
        (r for r in status["sounds"] if r["due"]),
        key=lambda r: (not r["needs_practice"], -r["strong_share"], r["sound"]),
    )
    if not due:
        return ""
    more = f" +{len(due) - 1}" if len(due) > 1 else ""
    return f"{_name(due[0]['sound'], names)} due{more}"


def table(status, names: dict) -> list:
    """`parrot status`, one row per sound: name, new clips, attempts, near-miss share, retries, why it is due."""
    return [
        (
            _name(r["sound"], names),
            f"{r['labeled_new']}/{COMPARE_CLIPS}",
            str(r["attempts"]),
            f"{r['strong_share']:.0%}",
            str(r["retries"]),
            "; ".join(r["why"]),
        )
        for r in status["sounds"]
    ]
