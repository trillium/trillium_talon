"""The voice activity tail: one JSON line per event, counts only, one file per local day.

No Talon imports: the Talon glue (`recorder.py`) and `.scripts/voice_stats.py` share it.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from pathlib import Path

DEFAULT_DIR = Path.home() / ".local" / "state" / "voice-activity"

# The only fields a line may carry besides ts, mac, kind and origin; others are dropped here.
# Only the names are limited: a caller passes counts and fixed labels, never recognized text.
FIELDS = {
    "command": ("words", "commands", "ms", "mode"),
    "sound": ("sound", "did"),
    "button": ("key", "watched"),
    "dictation": ("source", "words", "ms"),
    "duet": ("words", "messages"),
    "session": ("session", "stream"),
}
ORIGINS = ("mic", "mimic", "phone", "handy", "talon", "key", "duet")


def resolve_dir(configured, talon_home=None) -> Path:
    """The tail folder: `configured` or the default, and never inside Talon's own folder."""
    path = Path(configured).expanduser() if configured else DEFAULT_DIR
    home = Path(talon_home) if talon_home else Path.home() / ".talon"
    if path.resolve().is_relative_to(home.resolve()):
        print(f"[voice_activity] {path} is under Talon's folder; using {DEFAULT_DIR}")
        return DEFAULT_DIR
    return path


def day_file(directory, when: datetime) -> Path:
    return Path(directory) / f"events-{when:%Y-%m-%d}.jsonl"


def event(kind: str, origin: str, mac: str, when: datetime | None = None, **counts):
    if origin not in ORIGINS:
        raise ValueError(f"unknown origin {origin!r}")
    line = {
        "ts": (when or datetime.now()).astimezone().isoformat(timespec="milliseconds"),
        "mac": mac,
        "kind": kind,
        "origin": origin,
    }
    line.update({name: counts[name] for name in FIELDS[kind] if name in counts})
    return line


def append(directory, line: dict) -> None:
    path = day_file(directory, datetime.fromisoformat(line["ts"]))
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # One write of one whole line in append mode: Talon and the script can both write.
    handle = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(handle, (json.dumps(line, separators=(",", ":")) + "\n").encode())
    finally:
        os.close(handle)


def read(directory, since: datetime, until: datetime) -> list[dict]:
    """Events with `since <= ts <= until` (both timezone-aware), oldest first."""
    found = []
    # A day of margin each side: the file is named for the day in the writer's timezone.
    day = since.astimezone().date() - timedelta(days=1)
    last = until.astimezone().date() + timedelta(days=1)
    while day <= last:
        path = Path(directory) / f"events-{day:%Y-%m-%d}.jsonl"
        day += timedelta(days=1)
        if not path.exists():
            continue
        for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                line = json.loads(raw)
                when = datetime.fromisoformat(line["ts"])
            except (ValueError, KeyError, TypeError):
                continue  # a torn line costs one event, not the summary
            if since <= when <= until:
                found.append((when, line))
    return [line for _, line in sorted(found, key=lambda pair: pair[0])]
