"""The `parrot status` panel."""

from talon import ui
from talon.skia.canvas import Canvas as SkiaCanvas
from talon.ui import Rect

from ...utils.overlay_kit import DismissibleOverlay, draw_panel_frame, draw_separator
from .parrot_retrain import MODEL_READY

PANEL_BG = "1a1a2eee"
PANEL_BORDER = "4a4a8a"
ACCENT = "44cc66ff"
TEXT = "ccccccff"
DIM = "888888ff"
PAD = 24
ROW_H = 24
HEAD = ("Sound", "New clips", "Attempts, 7 days", "Near-miss", "Retries", "Due because")
COLUMNS = (0, 130, 225, 355, 445, 520)  # left edge of each column, from the padding
MIN_WIDTH = 760
TOP = 92  # rows start this far below the panel's top

_view = None  # {"rows": parrot_retrain.table(), "model_ready": bool}


def draw(c: SkiaCanvas, view: dict, screen: Rect) -> Rect:
    c.paint.textsize = 13
    why_width = max(
        (c.paint.measure_text(r[5])[1].width for r in view["rows"] if r[5]), default=0
    )
    width = max(MIN_WIDTH, COLUMNS[5] + why_width + 2 * PAD)
    footer = f"{MODEL_READY}: say parrot model install" if view["model_ready"] else ""
    height = TOP + ROW_H * len(view["rows"]) + (ROW_H if footer else 0) + PAD
    x = screen.x + (screen.width - width) / 2
    y = screen.y + (screen.height - height) / 2
    rect = Rect(x, y, width, height)
    draw_panel_frame(c, rect, 16, PANEL_BG, PANEL_BORDER)

    def write(text, left, top, size, color):
        c.paint.textsize = size
        c.paint.color = color
        c.draw_text(text, x + PAD + left, y + top)

    write("Parrot sounds", 0, 34, 16, TEXT)
    for left, head in zip(COLUMNS, HEAD, strict=True):
        write(head, left, 66, 12, DIM)
    draw_separator(c, x + PAD, x + width - PAD, y + 74, PANEL_BORDER)
    for i, row in enumerate(view["rows"]):
        for left, cell in zip(COLUMNS, row, strict=True):
            write(cell, left, TOP + ROW_H * i, 13, ACCENT if row[5] else TEXT)
    if footer:
        write(footer, 0, TOP + ROW_H * len(view["rows"]), 13, ACCENT)
    return rect


def _on_draw(c: SkiaCanvas, overlay: DismissibleOverlay):
    if _view is None:
        return
    rect = draw(c, _view, ui.main_screen().rect)
    overlay.set_panel_rect(rect)
    overlay.draw_close_hint(c, rect.x, rect.y, rect.width, 16)


_overlay = DismissibleOverlay(on_draw=_on_draw, auto_hide="60s")


def show(view: dict) -> None:
    global _view
    _view = view
    _overlay.show()


def hide() -> None:
    _overlay.hide()
