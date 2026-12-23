"""Summary arithmetic over tail events. No Talon imports."""

from collections import Counter
from datetime import datetime, timedelta

from . import tail


def summarize(events: list[dict]) -> dict:
    """Totals for a stretch of the tail. Mimicked events are only counted as left out."""
    out = {
        "command_phrases": 0,
        "commands_run": 0,
        "command_words": 0,
        "handy_takes": 0,
        "talon_dictations": 0,
        "dictation_words": 0,
        "duet_words": 0,
        "duet_messages": 0,
        "duet_reported": False,
        "sounds_acted": 0,
        "sounds_heard": 0,
        "buttons": 0,
        "buttons_watched": 0,
        "talk_ms": 0,
        "dictation_ms": 0,
        "left_out": 0,
    }
    acted = Counter()
    for e in events:
        kind = e.get("kind")
        if kind == "session":
            continue
        if e.get("origin") == "mimic":
            out["left_out"] += 1
            continue
        if kind == "command":
            out["command_phrases"] += 1
            out["commands_run"] += e.get("commands", 0)
            out["command_words"] += e.get("words", 0)
            out["talk_ms"] += e.get("ms", 0)
        elif kind == "dictation":
            key = "handy_takes" if e.get("source") == "handy" else "talon_dictations"
            out[key] += 1
            out["dictation_words"] += e.get("words", 0)
            out["talk_ms"] += e.get("ms", 0)
            out["dictation_ms"] += e.get("ms", 0)
        elif kind == "duet":
            out["duet_reported"] = True
            out["duet_words"] += e.get("words", 0)
            out["duet_messages"] += e.get("messages", 0)
        elif kind == "sound":
            if e.get("did", "none") == "none":
                out["sounds_heard"] += 1
            else:
                out["sounds_acted"] += 1
                acted[(e.get("sound"), e.get("did"))] += 1
        elif kind == "button":
            out["buttons_watched" if e.get("watched") else "buttons"] += 1
    out["acted"] = [(s, d, n) for (s, d), n in acted.most_common()]
    out["words"] = out["command_words"] + out["dictation_words"] + out["duet_words"]
    return out


def last_session(
    directory,
    now: datetime | None = None,
    days: int = 7,
    stream: bool | None = None,
):
    """`(start, end, stream, running)` of one session in the tail, or None.

    Stream and off-stream sessions run side by side; a new start replaces the one of its own
    kind. `stream` picks a kind. Without it a running session wins, then the newest start.
    """
    now = now or datetime.now().astimezone()
    sessions = {}  # kind -> [start, end]
    for e in tail.read(directory, now - timedelta(days=days), now):
        if e.get("kind") != "session":
            continue
        kind = bool(e.get("stream"))
        when = datetime.fromisoformat(e["ts"])
        if e.get("session") == "start":
            sessions[kind] = [when, None]
        elif e.get("session") == "stop" and kind in sessions:
            sessions[kind][1] = sessions[kind][1] or when
    found = [
        (end is None, start, end, kind)
        for kind, (start, end) in sessions.items()
        if stream in (None, kind)
    ]
    if not found:
        return None
    running, start, end, kind = max(found, key=lambda s: s[:2])
    return start, end or now, kind, running


def today(now: datetime | None = None):
    now = now or datetime.now().astimezone()
    return now.replace(hour=0, minute=0, second=0, microsecond=0), now
