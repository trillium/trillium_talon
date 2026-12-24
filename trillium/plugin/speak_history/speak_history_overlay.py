"""
Speak History Overlay - Persistent canvas showing paginated history entries

Full-screen dimmed backdrop with two panels: a main content panel showing
history entries, and a smaller command reference panel to the right.
Reuses the speak_review teal/amber palette.
Uses DismissibleOverlay for lifecycle management.
"""

from typing import NamedTuple

from talon import ui
from talon.skia.canvas import Canvas as SkiaCanvas
from talon.ui import Rect

from ...utils.overlay_kit import (
    HIGHLIGHT_PLAYING,
    HIGHLIGHT_SELECTED,
    HIGHLIGHT_SELECTED_FILL,
    DismissibleOverlay,
    draw_close_hint,
    draw_dim_backdrop,
    draw_panel_frame,
    draw_row_highlight,
    draw_separator,
)
from ...utils.overlay_selector import overlay_labels

# ── Color palette (same teal / amber as speak_review) ──

DIM_BG = "000000cc"
PANEL_COLOR = "1a2e2eee"
PANEL_BORDER = "4a8a7a"
CORNER_RADIUS = 16
PANEL_PAD = 40
CMD_PAD = 24  # tighter padding for command panel

TEXT_COLOR = "ffffffff"
DIM_COLOR = "aaaaaa"
ACCENT = "5ab5a0"
SECTION_COLOR = "8abfa5"
LINE_COLOR = "3a5a5a"
CLAUSE_ACTIVE = "f5c518"  # text of the clause being spoken
CLAUSE_LABEL_COLOR = "f5c518"

# ── Font sizes ──

HEADER_SIZE = 36
SUBTITLE_SIZE = 16
ROW_NUM_SIZE = 16
CALLER_SIZE = 16
TIME_SIZE = 14
ENTRY_TEXT_SIZE = 16
CLAUSE_LABEL_SIZE = 14
HINT_CMD_SIZE = 16
HINT_DETAIL_SIZE = 16
CMD_HEADER_SIZE = 20

ROW_PAD = 12
ENTRY_GAP = 8
PANEL_GAP = 16  # gap between main and command panels
SCREEN_MARGIN = 40  # screen height the main panel always leaves free

# ── State ──

_entries: list[dict] = []
_first_entry: int = 0  # how many entries of the history come before this page
_first_line: int = 0  # line of the first entry this page starts at
_total_count: int = 0
_caller_filter: str = ""
_playing_history_id: int | None = None
_playing_clause_idx: int | None = None
_selected_shape_idx: int | None = None
# What the last draw put on the page; None and 0 until update() has been drawn.
_shown_count: int = 0
_next_start: tuple[int, int] | None = None

HINTS = [
    ('"<shape>"', "select entry"),
    ('"<letter>"', "play clause"),
    ('"<shape> <letter>"', "select + play"),
    ('"next"', "next page"),
    ('"previous"', "previous page"),
    ('"replay <number>"', "re-speak entry"),
    ('"replay last <number>"', "re-speak last N"),
    ('"skip"', "skip audio"),
    ('"spoken sudo kill"', "stop all audio"),
    ('"spoken sudo restart"', "restart daemon"),
    ('"show <caller>"', "filter by caller"),
    ('"show all"', "clear filter"),
    ('"spoken close"', "close"),
]

TEXT_INDENT = 16
LINE_HEIGHT = ENTRY_TEXT_SIZE + 4
HEADER_HEIGHT = PANEL_PAD + HEADER_SIZE + 8 + SUBTITLE_SIZE + 16


class _Part(NamedTuple):
    """The lines of one entry that are on this page."""

    lines: list[tuple[int, str]]  # (clause index, text)
    continued: bool  # the entry's first lines are on an earlier page
    cut: bool  # the entry's last lines are on the next page


def _wrap_text(c: SkiaCanvas, text: str, max_width: float) -> list[str]:
    """Word-wrap text to fit within max_width pixels."""
    words = text.split()
    if not words:
        return [""]
    lines = []
    current = words[0]
    for word in words[1:]:
        candidate = current + " " + word
        w = c.paint.measure_text(candidate)[1].width
        if w <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def _wrap_entry(c: SkiaCanvas, entry: dict, max_width: float) -> list[tuple[int, str]]:
    """The entry's text as (clause index, line), each clause starting on its own line."""
    clauses = entry.get("clauses") or [entry.get("text", "")]
    return [
        (ci, line)
        for ci, clause in enumerate(clauses)
        for line in _wrap_text(c, clause, max_width)
    ]


def _entry_row_height(line_count: int) -> float:
    """Height of one entry, from its label down to its separator line."""
    return ROW_NUM_SIZE + ENTRY_GAP + line_count * LINE_HEIGHT + ROW_PAD


def _entry_height(line_count: int) -> float:
    """Height one entry takes from the page, its separator and the gap below included."""
    return _entry_row_height(line_count) + 1 + ROW_PAD


def _fill_page(
    entries: list[list[tuple[int, str]]], first_line: int, room: float
) -> tuple[list[_Part], tuple[int, int]]:
    """Choose what fits in `room`: the parts to draw, and where the next page starts.

    That start is (entries to move past, line within the entry then first). Only an
    entry taller than a whole page is split; any other moves to the next page whole.
    """
    parts: list[_Part] = []
    for i, lines in enumerate(entries):
        # The last line at most: a display changed to a wider one wraps into fewer lines.
        start = min(first_line, len(lines) - 1) if i == 0 else 0
        rest = lines[start:]
        if _entry_height(len(rest)) <= room:
            parts.append(_Part(rest, continued=start > 0, cut=False))
            room -= _entry_height(len(rest))
            continue
        if parts:
            return parts, (i, 0)
        # One line's height stays free for the note that the entry goes on.
        count = max(1, int((room - _entry_height(1)) // LINE_HEIGHT))
        part = _Part(rest[:count], continued=start > 0, cut=True)
        return [part], (0, start + count)
    return parts, (len(entries), 0)


def _count_text() -> str:
    """Which entries of the history this page shows."""
    if _shown_count == 0 or _shown_count == _total_count:
        return f"{_total_count} entries"
    first, last = _first_entry + 1, _first_entry + _shown_count
    shown = f"{first}" if first == last else f"{first}\u2013{last}"
    return f"{shown} of {_total_count} entries"


def _calc_cmd_panel_size(c: SkiaCanvas) -> tuple[float, float]:
    """Calculate the command panel width and height."""
    # Measure widest hint row
    max_cmd_w = 0
    max_desc_w = 0
    c.paint.textsize = HINT_CMD_SIZE
    for cmd, desc in HINTS:
        cmd_w = c.paint.measure_text(cmd)[1].width
        desc_w = c.paint.measure_text(desc)[1].width
        max_cmd_w = max(max_cmd_w, cmd_w)
        max_desc_w = max(max_desc_w, desc_w)

    cmd_col_gap = 12
    w = CMD_PAD * 2 + max_cmd_w + cmd_col_gap + max_desc_w

    h = CMD_PAD
    h += CMD_HEADER_SIZE + 12  # "Commands" header + gap
    h += len(HINTS) * (HINT_CMD_SIZE + 8)
    h += CMD_PAD

    return w, h


def _draw_cmd_panel(c: SkiaCanvas, rect: Rect):
    """Draw the command reference panel."""
    draw_panel_frame(c, rect, CORNER_RADIUS, PANEL_COLOR, PANEL_BORDER)

    c.save()
    c.clip_rect(rect)

    cx = rect.x + CMD_PAD
    cy = rect.y + CMD_PAD

    # Header
    c.paint.textsize = CMD_HEADER_SIZE
    c.paint.color = SECTION_COLOR
    c.draw_text("Commands", cx, cy + CMD_HEADER_SIZE)
    cy += CMD_HEADER_SIZE + 12

    # Measure cmd column width for alignment
    max_cmd_w = 0
    c.paint.textsize = HINT_CMD_SIZE
    for cmd, _ in HINTS:
        w = c.paint.measure_text(cmd)[1].width
        max_cmd_w = max(max_cmd_w, w)
    cmd_col_w = max_cmd_w + 12

    for cmd, desc in HINTS:
        c.paint.textsize = HINT_CMD_SIZE
        c.paint.color = TEXT_COLOR
        c.draw_text(cmd, cx, cy + HINT_CMD_SIZE)
        c.paint.color = DIM_COLOR
        c.draw_text(desc, cx + cmd_col_w, cy + HINT_CMD_SIZE)
        cy += HINT_CMD_SIZE + 8

    c.restore()


def _on_draw(c: SkiaCanvas, overlay: DismissibleOverlay):
    global _shown_count, _next_start
    screen = ui.main_screen()
    sr = screen.rect

    # Full-screen dim backdrop
    draw_dim_backdrop(c, sr, DIM_BG)

    entry_count = len(_entries)

    # Calculate command panel size first
    cmd_w, cmd_h = _calc_cmd_panel_size(c)

    # Main panel sizing
    main_w = sr.width * 0.50
    content_w = main_w - PANEL_PAD * 2
    text_wrap_w = content_w - TEXT_INDENT

    c.paint.textsize = ENTRY_TEXT_SIZE
    wrapped_entries = [_wrap_entry(c, entry, text_wrap_w) for entry in _entries]
    room = sr.height - SCREEN_MARGIN - HEADER_HEIGHT - PANEL_PAD
    parts, _next_start = _fill_page(wrapped_entries, _first_line, room)
    _shown_count = len(parts)

    # Calculate main panel height (no hints now)
    main_h = HEADER_HEIGHT + PANEL_PAD
    if entry_count == 0:
        main_h += ENTRY_TEXT_SIZE + ROW_PAD
    else:
        main_h += sum(_entry_height(len(part.lines) + part.cut) for part in parts)

    # Position both panels centered as a group
    total_w = main_w + PANEL_GAP + cmd_w
    group_x = sr.x + (sr.width - total_w) / 2

    main_x = group_x
    main_y = sr.y + (sr.height - main_h) / 2

    cmd_x = group_x + main_w + PANEL_GAP
    cmd_y = sr.y + (sr.height - cmd_h) / 2

    # ── Draw main panel ──
    main_rect = Rect(main_x, main_y, main_w, main_h)
    draw_panel_frame(c, main_rect, CORNER_RADIUS, PANEL_COLOR, PANEL_BORDER)

    c.save()
    c.clip_rect(main_rect)

    cx = main_x + PANEL_PAD
    cy = main_y + PANEL_PAD

    # Header
    c.paint.textsize = HEADER_SIZE
    c.paint.color = TEXT_COLOR
    c.draw_text("Speak History", cx, cy + HEADER_SIZE)

    draw_close_hint(
        c,
        '"spoken close"',
        HINT_DETAIL_SIZE,
        DIM_COLOR,
        main_x,
        main_y,
        main_w,
        PANEL_PAD,
    )
    cy += HEADER_SIZE + 8

    # Subtitle
    c.paint.textsize = SUBTITLE_SIZE
    c.paint.color = DIM_COLOR
    subtitle = []
    if _caller_filter:
        subtitle.append(f"caller: {_caller_filter}")
    subtitle.append(_count_text())
    c.draw_text("  \u00b7  ".join(subtitle), cx, cy + SUBTITLE_SIZE)
    cy += SUBTITLE_SIZE + 16

    # Entry rows
    if entry_count == 0:
        c.paint.textsize = ENTRY_TEXT_SIZE
        c.paint.color = DIM_COLOR
        c.draw_text("No entries found.", cx, cy + ENTRY_TEXT_SIZE)
    else:
        labels = overlay_labels(len(parts), mode="shape")
        for i, part in enumerate(parts):
            entry = _entries[i]
            is_selected = i == _selected_shape_idx
            is_playing = (
                _playing_history_id is not None
                and entry.get("id") == _playing_history_id
            )

            if is_selected or is_playing:
                draw_row_highlight(
                    c,
                    cx - TEXT_INDENT,
                    cy,
                    content_w + TEXT_INDENT,
                    _entry_row_height(len(part.lines) + part.cut),
                    bar_color=HIGHLIGHT_SELECTED if is_selected else HIGHLIGHT_PLAYING,
                    fill_color=HIGHLIGHT_SELECTED_FILL if is_selected else None,
                )

            c.paint.textsize = ROW_NUM_SIZE
            c.paint.color = HIGHLIGHT_SELECTED if is_selected else SECTION_COLOR
            num_text = f"{labels[i]}."
            c.draw_text(num_text, cx, cy + ROW_NUM_SIZE)
            num_w = c.paint.measure_text(num_text)[1].width + 8

            c.paint.color = ACCENT
            caller_text = entry.get("caller", "") or ""
            if part.continued:
                caller_text = f"{caller_text} (continued)".lstrip()
            c.draw_text(caller_text, cx + num_w, cy + ROW_NUM_SIZE)

            c.paint.textsize = TIME_SIZE
            c.paint.color = DIM_COLOR
            time_text = entry.get("relative_time", "")
            time_w = c.paint.measure_text(time_text)[1].width
            c.draw_text(time_text, cx + content_w - time_w, cy + ROW_NUM_SIZE)

            cy += ROW_NUM_SIZE + ENTRY_GAP

            letters = overlay_labels(part.lines[-1][0] + 1, mode="letter")
            last_ci = None
            for ci, line in part.lines:
                if is_selected and ci != last_ci and ci < len(letters):
                    c.paint.textsize = CLAUSE_LABEL_SIZE
                    c.paint.color = CLAUSE_LABEL_COLOR
                    c.draw_text(f"{letters[ci]}.", cx, cy + ENTRY_TEXT_SIZE)
                last_ci = ci

                c.paint.textsize = ENTRY_TEXT_SIZE
                if is_playing and ci == _playing_clause_idx:
                    c.paint.color = CLAUSE_ACTIVE
                else:
                    c.paint.color = TEXT_COLOR if ci % 2 == 0 else DIM_COLOR
                c.draw_text(line, cx + TEXT_INDENT, cy + ENTRY_TEXT_SIZE)
                cy += LINE_HEIGHT

            if part.cut:
                c.paint.textsize = HINT_DETAIL_SIZE
                c.paint.color = ACCENT
                c.draw_text(
                    '"next" shows the rest', cx + TEXT_INDENT, cy + ENTRY_TEXT_SIZE
                )
                cy += LINE_HEIGHT

            cy += ROW_PAD

            draw_separator(c, cx, cx + content_w, cy, LINE_COLOR)
            cy += ROW_PAD

    c.restore()

    # ── Draw command panel ──
    cmd_rect = Rect(cmd_x, cmd_y, cmd_w, cmd_h)
    _draw_cmd_panel(c, cmd_rect)

    # Register both panel rects for click-outside detection
    overlay.set_panel_rects([main_rect, cmd_rect])


_on_hide_callback = None


def _on_overlay_hide():
    if _on_hide_callback:
        _on_hide_callback()


_overlay = DismissibleOverlay(
    on_draw=_on_draw, auto_hide=None, on_hide=_on_overlay_hide
)


def set_on_hide(callback):
    """Register a callback for when the overlay is dismissed."""
    global _on_hide_callback
    _on_hide_callback = callback


def update(
    entries: list[dict],
    first_entry: int,
    first_line: int,
    total_count: int,
    caller_filter: str,
    playing_history_id: int | None,
    playing_clause_idx: int | None,
    selected_shape_idx: int | None,
):
    """Update overlay state and re-freeze the canvas."""
    global _entries, _first_entry, _first_line, _total_count, _caller_filter
    global _playing_history_id, _playing_clause_idx, _selected_shape_idx
    global _shown_count, _next_start
    _entries = entries
    _first_entry = first_entry
    _first_line = first_line
    _total_count = total_count
    _caller_filter = caller_filter
    _playing_history_id = playing_history_id
    _playing_clause_idx = playing_clause_idx
    _selected_shape_idx = selected_shape_idx
    _shown_count = 0
    _next_start = None
    _overlay.freeze()


def shown_count() -> int:
    """How many of the entries given to update() are on the page, whole or in part."""
    return _shown_count


def next_start() -> tuple[int, int] | None:
    """Where the next page starts: (entries to move past, line within the entry then first)."""
    return _next_start


def show():
    """Create and show the overlay canvas."""
    _overlay.show()


def hide():
    """Destroy the overlay canvas."""
    _overlay.hide()
