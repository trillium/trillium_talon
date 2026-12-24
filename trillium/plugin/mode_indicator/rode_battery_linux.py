"""RØDE Wireless GO II battery ticks inside the mode indicator bar (Linux only).

No extra window or row: three thin columns (RX, TX1, TX2) drawn between the mic circle
and the CPU graph, inside space the bar already occupies. State comes from the
rode-watch daemon's atomically written ~/.cache/rode-watch/state.json; this file reacts
to changes through Talon's fs watch (no polling, no subprocesses, nothing in on_draw but
drawing). Event feedback is a short colour pulse on the affected column. A dashed
outline marks a transmitter percentage whose decode is still unverified.

mode_indicator.py calls draw_ticks(); everything returns immediately off Linux.
"""

import json
import sys
import time
from pathlib import Path

from talon import app, cron, fs
from talon.ui import Rect

STATE_DIR = Path.home() / ".cache" / "rode-watch"
STATE_FILE = STATE_DIR / "state.json"
PULSE_SECONDS = 3.0
_LINUX = app.platform == "linux"
_INDICATOR_MODULE = __name__.rpartition(".")[0] + ".mode_indicator"

_state = None
_seen_seq = 0
_pulse = {}  # column index -> (until_monotonic, colour)
_pulse_job = None

# --- battery health buckets (tune here). Inclusive percent ranges. ---
GREEN_LOW = 60  # green  "good":      GREEN_LOW .. 100   (always 5 squares)
YELLOW_LOW = 35  # yellow "ok":        YELLOW_LOW .. GREEN_LOW-1
ORANGE_LOW = 15  # orange "low":       ORANGE_LOW .. YELLOW_LOW-1
#                   red    "very low":   0 .. ORANGE_LOW-1
SQUARES = 5
STALE_SECONDS = 180  # state.json older than this = watcher not running: draw nothing
C_GREEN, C_YELLOW, C_ORANGE, C_RED = "3ddc84", "ffd60a", "ff9f0a", "ff3b30"
DIM_ALPHA, FULL_ALPHA = "33", "ff"
WHITE, DIM = "ffffffcc", "ffffff44"
GREEN, RED = C_GREEN + "ff", C_RED + "ff"  # pulse colours


def bucket_squares(pct):
    """Pure: percent -> (bucket name, filled squares 1..5).

    green always shows all squares; the other buckets show ceil(5 * (p - low + 1) /
    (high - low + 1)) clamped to 1..5, so the top of a bucket is 5 and the bottom is 1."""
    p = max(0, min(100, int(pct)))
    if p >= GREEN_LOW:
        return "green", SQUARES
    for name, low, high in (
        ("yellow", YELLOW_LOW, GREEN_LOW - 1),
        ("orange", ORANGE_LOW, YELLOW_LOW - 1),
        ("red", 0, ORANGE_LOW - 1),
    ):
        if p >= low:
            n = -(-SQUARES * (p - low + 1) // (high - low + 1))  # ceil
            return name, max(1, min(SQUARES, n))
    return "red", 1


BUCKET_COLOR = {"green": C_GREEN, "yellow": C_YELLOW, "orange": C_ORANGE, "red": C_RED}


def columns(state):
    """Pure: [(label, connected, percent, verified)] for RX, TX1, TX2."""
    bat = (state or {}).get("battery") or {}
    rx = bat.get("receiver") or {}
    cols = [
        (
            "RX",
            bool(state and state.get("rx_present") and rx.get("ok")),
            rx.get("percent"),
            True,
        )
    ]
    for key, label in (("transmitter1", "TX1"), ("transmitter2", "TX2")):
        tx = bat.get(key) or {}
        cols.append(
            (
                label,
                bool(tx.get("connected")),
                tx.get("percent"),
                bool(tx.get("decode_verified")),
            )
        )
    return cols


def pulse_targets(event):
    """Pure: (column indexes, colour) for an event dict, or None."""
    if not event:
        return None
    text, kind = event.get("text", ""), event.get("kind", "")
    cols = [i for i, name in ((1, "TX1"), (2, "TX2")) if name in text] or [0, 1, 2]
    if kind in ("back", "tx") and "connected" in text and "disconnected" not in text:
        return cols, GREEN
    if kind in ("back", "source", "hid") and "appeared" in text or kind == "back":
        return cols, GREEN
    return cols, RED


def _redraw():
    # Read from sys.modules, not imported, for the reason mode_indicator.py gives.
    mode_indicator = sys.modules.get(_INDICATOR_MODULE)
    if mode_indicator is None:
        return
    try:
        mode_indicator.update_indicator()
    except Exception as e:
        print(f"[rode_battery_linux] redraw failed: {e}")


def _pulse_tick():
    global _pulse_job
    now = time.monotonic()
    for k in [k for k, (until, _c) in _pulse.items() if until <= now]:
        del _pulse[k]
    if not _pulse and _pulse_job is not None:
        cron.cancel(_pulse_job)
        _pulse_job = None
    _redraw()


def _load(*_args):
    """fs-watch callback and initial load: read state.json, start a pulse on a new event."""
    global _state, _seen_seq, _pulse_job
    try:
        state = json.loads(STATE_FILE.read_text())
    except Exception:
        return
    _state = state
    ev = state.get("last_event")
    if ev and ev.get("seq", 0) > _seen_seq:
        first = _seen_seq == 0
        _seen_seq = ev["seq"]
        target = None if first else pulse_targets(ev)
        if target:
            idxs, colour = target
            for i in idxs:
                _pulse[i] = (time.monotonic() + PULSE_SECONDS, colour)
            if _pulse_job is None:
                _pulse_job = cron.interval("300ms", _pulse_tick)
    _redraw()


def stale(state):
    return not state or time.time() - state.get("updated", 0) > STALE_SECONDS


def visible_columns(state):
    """Pure: columns to draw. Receiver absent (or watcher stale) -> nothing at all;
    otherwise RX plus only the connected transmitters (a vanished one only while it pulses)."""
    if stale(state):
        return []
    cols = columns(state)
    if not cols[0][1]:
        return []
    return [(i, c) for i, c in enumerate(cols) if i == 0 or c[1] or i in _pulse]


def draw_ticks(c, x0, avail_w, top, bottom):
    """Draw stacks of SQUARES small squares into [x0, x0+avail_w] x [top, bottom]. Off Linux: no-op."""
    if not _LINUX or avail_w < 9:
        return
    vis = visible_columns(_state)
    if not vis:
        return
    gap = 1.5
    tw = min(9.0, (avail_w - gap * 2) / 3)
    height = bottom - top
    sq_gap = 0.5
    sq_h = (height - sq_gap * (SQUARES - 1)) / SQUARES
    now = time.monotonic()
    for slot, (i, (_label, connected, pct, verified)) in enumerate(vis):
        x = x0 + slot * (tw + gap)
        pulsing = i in _pulse and _pulse[i][0] > now
        if pulsing:
            c.paint.style = c.paint.Style.STROKE
            c.paint.stroke_width = 1.5
            c.paint.color = _pulse[i][1]
            c.draw_rect(Rect(x - 0.7, top - 0.7, tw + 1.4, height + 1.4))
        if not connected or not isinstance(pct, int):
            continue
        bucket, n = bucket_squares(pct)
        hue = BUCKET_COLOR[bucket]
        c.paint.style = c.paint.Style.FILL
        for k in range(SQUARES):  # k = 0 is the bottom square
            y = bottom - (k + 1) * sq_h - k * sq_gap
            c.paint.color = hue + (FULL_ALPHA if k < n else DIM_ALPHA)
            c.draw_rect(Rect(x, y, tw, sq_h))
        if not verified:  # dotted outline = decode unverified
            c.paint.style = c.paint.Style.STROKE
            c.paint.stroke_width = 0.6
            c.paint.color = WHITE
            seg, yy = 1.2, top - 0.6
            while yy < bottom + 0.6:
                y2 = min(yy + seg, bottom + 0.6)
                c.draw_line(x - 0.6, yy, x - 0.6, y2)
                c.draw_line(x + tw + 0.6, yy, x + tw + 0.6, y2)
                yy += seg * 2


if _LINUX:
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        fs.watch(str(STATE_DIR), _load)
    except Exception as e:
        print(f"[rode_battery_linux] fs watch failed: {e}")
    cron.after("2s", _load)
