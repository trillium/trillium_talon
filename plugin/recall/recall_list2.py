"""recall list two: overlay of every firstmate (and second-mate) herdr tab, by machine.

Any tab whose label carries a mate mark (see _MATE_MARKS), duplicates included; transient
`fm-` worker tabs and scratch tabs are left out. One column per machine. Cache only (no subprocess); dismiss with "recall close" or Esc.
"""

from talon import Module, cron, ui
from talon.canvas import Canvas
from talon.skia.canvas import Canvas as SkiaCanvas
from talon.ui import Rect

from . import herdr_tabs
from .recall_overlay_shared import (
    HELP_ACCENT,
    HELP_BG_COLOR,
    HELP_DIM_COLOR,
    HELP_HEADER_SIZE,
    HELP_PANEL_PAD,
    HELP_SECTION_SIZE,
    HELP_TEXT_COLOR,
    _draw_close_hint,
    _draw_panel_frame,
    set_overlay_active,
)

mod = Module()

_canvas = None
_hide_job = None
_AUTO_HIDE = "20s"
_ROW = 28


# Firstmate / second-mate tabs carry a mark in their label (💎 for mates, 🧭⚓ for the local one);
# worker tabs (fm-...) and scratch tabs do not.
_MATE_MARKS = ("💎", "🧭", "⚓")


def _is_mate(label):
    return any(m in (label or "") for m in _MATE_MARKS)


def _columns():
    """[(machine label, [shown label, ...])] in HOSTS order, this laptop first."""
    cols = {}
    for host, tab in herdr_tabs.merge_tabs():
        label = tab.get("label") or ""
        if _is_mate(label):
            cols.setdefault(host or "this laptop", []).append(
                herdr_tabs.clean_label(label) or label
            )
    order = ["this laptop", *herdr_tabs.HOSTS]
    return [(h, sorted(cols[h], key=str.lower)) for h in order if cols.get(h)]


def _on_draw(c: SkiaCanvas):
    sr = ui.main_screen().rect
    c.paint.style = c.paint.Style.FILL
    c.paint.color = HELP_BG_COLOR
    c.draw_rect(Rect(sr.x, sr.y, sr.width, sr.height))

    cols = _columns()
    n = max(1, len(cols))
    panel_w = sr.width * 0.9
    col_w = (panel_w - 2 * HELP_PANEL_PAD) / n
    rows = max([len(v) for _, v in cols] or [1])
    panel_h = min(
        sr.height - 40, 2 * HELP_PANEL_PAD + HELP_HEADER_SIZE + 60 + (rows + 1) * _ROW
    )
    px = sr.x + (sr.width - panel_w) / 2
    py = sr.y + (sr.height - panel_h) / 2
    _draw_panel_frame(c, Rect(px, py, panel_w, panel_h))
    _draw_close_hint(c, px, py, panel_w)

    c.paint.color = HELP_ACCENT
    c.paint.textsize = HELP_HEADER_SIZE
    c.draw_text(
        "Firstmate tabs in herdr",
        px + HELP_PANEL_PAD,
        py + HELP_PANEL_PAD + HELP_HEADER_SIZE,
    )
    if not cols:
        c.paint.color = HELP_DIM_COLOR
        c.paint.textsize = HELP_SECTION_SIZE
        c.draw_text(
            "No tabs cached yet - try again in a few seconds",
            px + HELP_PANEL_PAD,
            py + HELP_PANEL_PAD + HELP_HEADER_SIZE + 50,
        )
        return
    top = py + HELP_PANEL_PAD + HELP_HEADER_SIZE + 50
    for i, (host, labels) in enumerate(cols):
        x = px + HELP_PANEL_PAD + i * col_w
        c.paint.color = HELP_ACCENT
        c.paint.textsize = HELP_SECTION_SIZE
        c.draw_text(f"{host} ({len(labels)})", x, top)
        c.paint.color = HELP_TEXT_COLOR
        c.paint.textsize = 20
        max_rows = max(1, int((py + panel_h - HELP_PANEL_PAD - top) // _ROW))
        for j, label in enumerate(labels[:max_rows]):
            c.draw_text(label, x, top + (j + 1) * _ROW)


def hide_list2():
    global _canvas, _hide_job
    if _hide_job:
        cron.cancel(_hide_job)
        _hide_job = None
    if _canvas:
        _canvas.unregister("draw", _on_draw)
        _canvas.close()
        _canvas = None
    set_overlay_active("list2", False)


def show_list2():
    global _canvas, _hide_job
    hide_list2()
    _canvas = Canvas.from_screen(ui.main_screen())
    _canvas.register("draw", _on_draw)
    set_overlay_active("list2", True)
    _hide_job = cron.after(_AUTO_HIDE, hide_list2)


@mod.action_class
class Actions:
    def recall_list_two():
        """Show every firstmate herdr tab, by machine"""
        show_list2()
