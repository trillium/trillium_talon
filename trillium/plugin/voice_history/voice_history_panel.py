"""The panel the `history ...` voice commands open. It is the only place a phrase is shown."""

from datetime import datetime

from talon.skia.canvas import Canvas as SkiaCanvas
from talon.ui import Rect

from ...utils.overlay_kit import DismissibleOverlay, draw_panel_frame, draw_separator

PANEL_BG = "1a1a2eee"
PANEL_BORDER = "4a4a8a"
ACCENT = "aa44ffff"
TEXT = "eeeeeeff"
DIM = "999999ff"
WIDTH = 900
PAD = 32
HEADER = 92
ROW = 48
FOOTER = 52
NUMBER = 40  # width of the spoken number before each phrase

_view = None


def when(ts: str) -> str:
    t = datetime.fromisoformat(ts)
    clock = f"{t:%I:%M %p}".lstrip("0")
    return f"{t:%a, %b} {t.day}, {t.year} · {clock}"


def height(view: dict) -> int:
    return HEADER + ROW * max(len(view["rows"]), 1) + FOOTER


def texts(view: dict) -> list[tuple]:
    """Everything the panel writes, as `(text, x, y, size, color)`."""
    out = [
        (view["title"], PAD, 44, 22, TEXT),
        (view["note"], PAD, 70, 14, DIM),
    ]
    y = HEADER
    for number, (line, detail) in enumerate(view["rows"], 1):
        left = PAD
        if view["numbered"]:
            out.append((str(number), PAD, y + 24, 16, ACCENT))
            left += NUMBER
        out += [
            (" ".join(line.split()), left, y + 22, 16, TEXT),
            (detail, left, y + 40, 12, DIM),
        ]
        y += ROW
    out.append((view["hint"], PAD, height(view) - 20, 14, DIM))
    return out


def _fit(c: SkiaCanvas, text: str, width: float) -> str:
    """Cut to one line; dictation can run to hundreds of words."""

    def fits(part):
        return c.paint.measure_text(part)[1].width <= width

    if fits(text):
        return text
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if fits(text[:middle] + "…"):
            low = middle
        else:
            high = middle - 1
    return text[:low] + "…"


def draw(c: SkiaCanvas, view: dict, x: float, y: float) -> Rect:
    rect = Rect(x, y, WIDTH, height(view))
    draw_panel_frame(c, rect, 16, PANEL_BG, PANEL_BORDER)
    draw_separator(c, x + PAD, x + WIDTH - PAD, y + HEADER - 8, PANEL_BORDER)
    for text, left, top, size, color in texts(view):
        c.paint.textsize = size
        c.paint.color = color
        c.draw_text(_fit(c, text, WIDTH - PAD - left), x + left, y + top)
    return rect


def _on_draw(c: SkiaCanvas, overlay: DismissibleOverlay):
    if _view is None:
        return
    screen = overlay.screen.rect
    x = screen.x + (screen.width - WIDTH) / 2
    y = screen.y + (screen.height - height(_view)) / 2
    overlay.set_panel_rect(draw(c, _view, x, y))
    overlay.draw_close_hint(c, x, y, WIDTH, 16)


def _forget():
    global _view
    _view = None


_overlay = DismissibleOverlay(on_draw=_on_draw, auto_hide="60s", on_hide=_forget)


def show(view: dict) -> None:
    global _view
    _view = view
    _overlay.show()


def hide() -> None:
    _overlay.hide()


def showing() -> bool:
    return _view is not None
