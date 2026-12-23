"""The session summary panel, in the OBS scene overlay's colors. Numbers only."""

from datetime import datetime

from talon import ui
from talon.skia.canvas import Canvas as SkiaCanvas
from talon.ui import Rect

from ..utils.overlay_kit import DismissibleOverlay, draw_panel_frame, draw_separator
from . import recorder

PANEL_BG = "1a1a2eee"
PANEL_BORDER = "4a4a8a"
ACCENT = "aa44ffff"
TEXT = "ccccccff"
DIM = "888888ff"
WIDTH = 750
HEIGHT = 434
PAD = 32
COLUMN = 368  # left edge of the second column, from the first
DID_PLURALS = {
    "repeat": "repeats",
    "reverse": "reverses",
    "scroll": "scrolls",
    "finish": "finishes",
    "wake": "wakes",
    "click": "clicks",
}

_view = None


def _plural(n: int, word: str) -> str:
    return f"{n:,} {word}{'' if n == 1 else 's'}"


def _when(start: datetime, end: datetime) -> str:
    def clock(t):
        return f"{t:%I:%M %p}".lstrip("0")

    return f"{start:%a, %b} {start.day} · {clock(start)} – {clock(end)}"


def texts(view: dict) -> list[tuple]:
    """Everything the panel writes, as `(text, x, y, size, color, align_right)`."""
    s = view["summary"]
    duet_line = (
        f"{s['duet_words']:,} to Duet" if s["duet_reported"] else "Duet not reported"
    )
    sounds = [
        f"{n:,} {sound} {DID_PLURALS.get(did, did) if n != 1 else did}"
        for sound, did, n in s["acted"][:2]
    ]
    more = sum(n for _, _, n in s["acted"][2:])
    # A second line: both kinds of note together are wider than the column.
    rest = [f"{more:,} more"] if more else []
    if s["sounds_heard"]:
        rest.append(f"{s['sounds_heard']:,} heard only")
    takes = [_plural(s["handy_takes"], "Handy take")]
    if s["talon_dictations"]:
        takes.append(_plural(s["talon_dictations"], "Talon dictation phrase"))
    total = f"{s['words']:,}"
    left, right, edge = PAD, PAD + COLUMN, WIDTH - PAD
    out = [
        (view["title"], left, 42, 14, DIM, False),
        (
            f"{_when(view['start'], view['end'])} · {recorder.MAC}",
            edge,
            42,
            13,
            DIM,
            True,
        ),
        (total, left, 108, 52, ACCENT, False),
        ("words spoken", None, 102, 14, TEXT, False),
        (
            f"{s['command_words']:,} in commands · {s['dictation_words']:,} dictated · {duet_line}",
            left,
            134,
            13,
            DIM,
            False,
        ),
    ]
    cells = [
        (left, 182, "Voice commands", f"{s['command_phrases']:,}",
         _plural(s["commands_run"], "command") + " run"),
        (right, 182, "Dictation", _plural(s["dictation_words"], "word"), " · ".join(takes)),
        (left, 262, "Sounds that acted", f"{s['sounds_acted']:,}", " · ".join(sounds)),
        (right, 262, "Button presses", f"{s['buttons']:,}",
         f"{s['buttons_watched']:,} more on keys Talon only watches"
         if s["buttons_watched"] else ""),
        (left, 350, "Talk time", f"{s['talk_ms'] / 60000:.1f} min",
         f"{s['dictation_ms'] / 60000:.1f} min dictating"),
        (right, 350, "Duet",
         f"{s['duet_words']:,} words" if s["duet_reported"] else "–",
         _plural(s["duet_messages"], "message") if s["duet_reported"] else "not reported"),
    ]  # fmt: skip
    for x, y, label, value, note in cells:
        out += [
            (label, x, y, 13, DIM, False),
            (value, x, y + 26, 22, TEXT, False),
            (note, x, y + 46, 13, DIM, False),
        ]
    out.append((" · ".join(rest), left, 326, 13, DIM, False))
    footer = f"left out: {_plural(s['left_out'], 'event')} not from your microphone"
    out.append((footer, left, 414, 12, DIM, False))
    return out


def draw(c: SkiaCanvas, view: dict, x: float, y: float) -> Rect:
    rect = Rect(x, y, WIDTH, HEIGHT)
    draw_panel_frame(c, rect, 16, PANEL_BG, PANEL_BORDER)
    draw_separator(c, x + PAD, x + WIDTH - PAD, y + 152, PANEL_BORDER)
    after_total = PAD
    for text, left, top, size, color, align_right in texts(view):
        c.paint.textsize = size
        c.paint.color = color
        width = c.paint.measure_text(text)[1].width if text else 0
        if left is None:
            left = (
                after_total  # "words spoken" follows the big number, whatever its width
            )
        elif align_right:
            left -= width
        if size == 52:
            after_total = left + width + 16
        c.draw_text(text, x + left, y + top)
    return rect


def _on_draw(c: SkiaCanvas, overlay: DismissibleOverlay):
    if _view is None:
        return
    screen = ui.main_screen().rect
    x = screen.x + (screen.width - WIDTH) / 2
    y = screen.y + (screen.height - HEIGHT) / 2
    overlay.set_panel_rect(draw(c, _view, x, y))
    overlay.draw_close_hint(c, x, y + HEIGHT - 52, WIDTH, 16)


_overlay = DismissibleOverlay(on_draw=_on_draw, auto_hide="60s")


def show(view: dict) -> None:
    global _view
    _view = view
    _overlay.show()


def hide() -> None:
    _overlay.hide()
