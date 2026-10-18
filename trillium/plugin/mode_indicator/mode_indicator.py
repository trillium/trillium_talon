import json
from pathlib import Path

from talon import Module, actions, app, cron, registry, resource, settings, skia, ui
from talon.canvas import Canvas, MouseEvent
from talon.screen import Screen
from talon.skia.canvas import Canvas as SkiaCanvas
from talon.skia.imagefilter import ImageFilter
from talon.types.point import Point2d
from talon.ui import Rect

from .sysmon_graph import measure_graph_width, draw_graph, usage_color
from . import mode_indicator_state  # Ensure state module is loaded so actions are registered

canvas: Canvas = None
# Mirror canvases for non-main displays (same shared state, own geometry). The
# main `canvas` global stays as-is so rowing_pacer's `mi.canvas` hook keeps working.
_extra_canvases: list[Canvas] = []
mod = Module()

# Track performance graph bounds for hover detection
_graph_left = 0
_graph_right = 0
_graph_top = 0
_graph_bottom = 0
_mouse_over_graph = False
_debounce_job = None  # Timer for debounce reset

state_path = str(Path(__file__).parent / "mode_indicator_state.json")

_state = {
    "mode": "",
    "microphone": "",
    "parrot_on": False,
    "command_text": "",
    "opposite_text": "",
    "bar_color_override": None,
    "week_percent": 0,
    "week_remaining": "",
    "static_percent": "",
    "five_hour_percent": 0,
    "five_hour_elapsed_percent": 0,
    "cpu_per_core": [],
    "mem_percent": 0,
    "mem_pressure": 0,
    "obs_streaming": False,
    "obs_recording": False,
    "obs_scene": "",
    "stream_live": False,
    "stream_viewers": 0,
    "stream_game": "",
    "stream_title": "",
    "stream_uptime": "",
    "sysmon_paused": False,
    "speak_status": "idle",
    "rode_battery_connected": False,
    "rode_battery_pct": None,
    "rode_battery_color": "unknown",
}


mod.setting(
    "mode_indicator_show",
    type=bool,
    default=False,
    desc="If true the mode indicator is shown",
)
mod.setting(
    "mode_indicator_show_usage",
    type=bool,
    default=True,
    desc="If true the Claude usage text and 5-hour gauges are shown in the bar",
)
mod.setting(
    "mode_indicator_show_mic_name",
    type=bool,
    default=False,
    desc="Show first two letters of microphone name if true",
)
mod.setting(
    "mode_indicator_size",
    type=float,
    default=25,
    desc="Mode indicator diameter in pixels",
)
mod.setting(
    "mode_indicator_x",
    type=float,
    default=0.437,
    desc="Mode indicator center X-position in percentages(0-1). 0=left, 1=right",
)
mod.setting(
    "mode_indicator_y",
    type=float,
    default=0,
    desc="Mode indicator center Y-position in percentages(0-1). 0=top, 1=bottom",
)
mod.setting(
    "mode_indicator_color_alpha",
    type=float,
    desc="Mode indicator alpha/opacity in percentages(0-1). 0=fully transparent, 1=fully opaque",
)
mod.setting(
    "mode_indicator_color_gradient",
    type=float,
    desc="Mode indicator gradient brightness in percentages(0-1). 0=darkest, 1=brightest",
)
mod.setting("mode_indicator_color_text", type=str)
mod.setting("mode_indicator_color_mute", type=str)
mod.setting("mode_indicator_color_sleep", type=str)
mod.setting("mode_indicator_color_dictation", type=str)
mod.setting("mode_indicator_color_mixed", type=str)
mod.setting("mode_indicator_color_command", type=str)
mod.setting("mode_indicator_color_other", type=str)
mod.setting("mode_indicator_color_friction", type=str, default="7d0000", desc="Color when friction capture mode is active")
mod.setting(
    "mode_indicator_sheen",
    type=bool,
    default=True,
    desc="If true, tint the WHOLE screen in the bar's override color (e.g. pondering purple) so a "
         "highlighted mode reads screen-wide, not just in the top bar",
)
mod.setting(
    "mode_indicator_sheen_alpha",
    type=float,
    default=0.22,
    desc="Full-screen mode-sheen opacity in percentages(0-1). 0=invisible, 1=fully opaque",
)
mod.setting(
    "mode_indicator_bar_height",
    type=float,
    default=25,
    desc="Top bar height in pixels",
)
mod.setting(
    "mode_indicator_bar_left_x",
    type=float,
    default=0.37,
    desc="Left edge of bar (0-1 fraction of screen width)",
)
mod.setting(
    "mode_indicator_bar_right_x",
    type=float,
    default=0.51,
    desc="Right edge of bar (0-1 fraction of screen width)",
)
mod.setting(
    "mode_indicator_text_left_x",
    type=float,
    default=0.38,
    desc="Column 1 text X-position (0-1). 0=left, 1=right",
)
mod.setting(
    "mode_indicator_text_right_x",
    type=float,
    default=0.45,
    desc="Column 2 text X-position (0-1). 0=left, 1=right",
)
mod.setting(
    "mode_indicator_text_y",
    type=float,
    default=11,
    desc="Bar text top-row Y-position in pixels from screen top",
)
mod.setting(
    "mode_indicator_stream_panel_left_x",
    type=float,
    default=0.27,
    desc="Left edge of streaming info panel (0-1 fraction of screen width)",
)

setting_paths = {
    "user.mode_indicator_show",
    "user.mode_indicator_size",
    "user.mode_indicator_x",
    "user.mode_indicator_y",
    "user.mode_indicator_color_alpha",
    "user.mode_indicator_color_gradient",
    "user.mode_indicator_color_mute",
    "user.mode_indicator_color_sleep",
    "user.mode_indicator_color_dictation",
    "user.mode_indicator_color_mixed",
    "user.mode_indicator_color_command",
    "user.mode_indicator_color_other",
    "user.mode_indicator_bar_height",
    "user.mode_indicator_bar_left_x",
    "user.mode_indicator_bar_right_x",
    "user.mode_indicator_text_left_x",
    "user.mode_indicator_text_right_x",
    "user.mode_indicator_text_y",
    "user.mode_indicator_stream_panel_left_x",
}


def get_mode_color() -> str:
    """Get color based on current Talon mode (for circle indicator)."""
    circle_override = _state.get("circle_override_color")
    if circle_override:
        return circle_override
    if _state["microphone"] == "None":
        return settings.get("user.mode_indicator_color_mute")
    mode = _state["mode"]
    if mode == "sleep":
        return settings.get("user.mode_indicator_color_sleep")
    elif mode == "dictation":
        return settings.get("user.mode_indicator_color_dictation")
    elif mode == "mixed":
        return settings.get("user.mode_indicator_color_mixed")
    elif mode == "command":
        return settings.get("user.mode_indicator_color_command")
    else:
        return settings.get("user.mode_indicator_color_other")


def get_bar_color() -> str:
    """Get color for top bar (supports override for friction mode, etc.)."""
    if _state["bar_color_override"]:
        return _state["bar_color_override"]
    return get_mode_color()


def get_alpha_color() -> str:
    return f"{int(settings.get('user.mode_indicator_color_alpha') * 255):02x}"


def get_gradient_color(color: str) -> str:
    factor = settings.get("user.mode_indicator_color_gradient")
    (r, g, b) = tuple(int(color[i : i + 2], 16) for i in (0, 2, 4))
    r, g, b = int(r * factor), int(g * factor), int(b * factor)
    return f"{r:02x}{g:02x}{b:02x}"


def _reset_debounce():
    """Reset debounce after mouse leaves + 1s."""
    global _mouse_over_graph, _debounce_job
    _mouse_over_graph = False
    _debounce_job = None


def on_mouse(e: MouseEvent):
    """Toggle pause when mouse enters graph, debounce until mouse leaves + 1s."""
    global _mouse_over_graph, _debounce_job

    # Check if mouse is within the performance graph bounds
    in_bounds = (_graph_left <= e.gpos.x <= _graph_right and
                 _graph_top <= e.gpos.y <= _graph_bottom)

    # Toggle on enter (only once per hover session)
    if in_bounds and not _mouse_over_graph:
        _mouse_over_graph = True
        # Cancel any pending debounce reset
        if _debounce_job:
            cron.cancel(_debounce_job)
            _debounce_job = None
        # Toggle the pause state
        actions.user.mode_indicator_toggle_sysmon()
    # Start debounce timer when leaving
    elif not in_bounds and _mouse_over_graph:
        if _debounce_job:
            cron.cancel(_debounce_job)
        # Reset after 1 second
        _debounce_job = cron.after("1s", _reset_debounce)


def on_draw(c: SkiaCanvas):
    """Draw on the main screen (rowing pacer hooks this canvas too)."""
    on_draw_for_screen(c, ui.main_screen(), track_mouse=True)


def _make_on_draw(screen: Screen):
    """Draw the same indicator on a non-main display (own geometry)."""

    def on_secondary_draw(c: SkiaCanvas):
        on_draw_for_screen(c, screen, track_mouse=False)

    return on_secondary_draw


def _is_focused_screen(screen: Screen) -> bool:
    """True if `screen` holds the focused window's center (or is the only/main screen)."""
    try:
        if len(ui.screens()) < 2:
            return True
        win = ui.active_window()
        r = win.rect
        cx, cy = r.left + r.width / 2, r.top + r.height / 2
        sr = screen.rect
        if sr.left <= cx < sr.left + sr.width and sr.top <= cy < sr.top + sr.height:
            return True
        # Focused window centre on no known screen -> fall back to the main screen.
        for other in ui.screens():
            o = other.rect
            if o.left <= cx < o.left + o.width and o.top <= cy < o.top + o.height:
                return False
        return screen == ui.main_screen()
    except Exception:
        return True


def on_draw_for_screen(c: SkiaCanvas, screen: Screen, track_mouse: bool):
    global _graph_left, _graph_right, _graph_top, _graph_bottom

    rect = screen.rect
    scale = screen.scale if app.platform != "mac" else 1

    # --- Full-screen mode sheen (drawn FIRST so bar/circle stay readable on top) ---
    # When a mode sets a bar color override (pondering purple 7b2fff, friction red, ...) the
    # top bar changes color; this tints the WHOLE screen that same color so the state reads
    # screen-wide, not just in the bar. Keys off the exact same override source get_bar_color()
    # uses, so trigger + color always match the bar with zero extra plumbing.
    sheen_override = _state.get("bar_color_override")
    if sheen_override and settings.get("user.mode_indicator_sheen"):
        sheen_hex = str(sheen_override).lstrip("#")
        # Pondering purple, multi-monitor: only the screen holding the focused window stays
        # purple; every other screen tints red (same see-through alpha, no border).
        if sheen_hex.lower() == "7b2fff" and not _is_focused_screen(screen):
            sheen_hex = "ff0000"
        sheen_alpha = max(0.0, min(1.0, settings.get("user.mode_indicator_sheen_alpha")))
        c.paint.shader = None
        c.paint.imagefilter = None
        c.paint.style = c.paint.Style.FILL
        c.paint.color = f"{sheen_hex}{int(sheen_alpha * 255):02x}"
        c.draw_rect(rect)

    # --- Compute shared geometry ---
    bar_height = settings.get("user.mode_indicator_bar_height") * scale
    radius = settings.get("user.mode_indicator_size") * scale / 2
    circle_center_x = rect.left + min(
        max(settings.get("user.mode_indicator_x") * rect.width, radius),
        rect.width - radius,
    )

    c.paint.textsize = 10
    c.paint.style = c.paint.Style.FILL

    # Both text columns are to the right of the circle (offset by this
    # screen's origin so mirrored displays draw in their own coordinates)
    text_col1_x = rect.left + rect.width * settings.get("user.mode_indicator_text_left_x")
    text_col2_x = rect.left + rect.width * settings.get("user.mode_indicator_text_right_x")

    # Prepare text content
    command_text = _state["command_text"]
    cmd_display = ""
    if command_text:
        cmd_display = command_text[:17] + "..." if len(command_text) > 20 else command_text

    opposite_text = _state["opposite_text"]
    opp_display = ""
    if opposite_text:
        opp_display = opposite_text[:17] + "..." if len(opposite_text) > 20 else opposite_text

    static_text = str(_state['static_percent'])
    week_remaining = _state.get("week_remaining", "")
    week_text = f"{_state['week_percent']}%  {week_remaining}" if week_remaining else f"{_state['week_percent']}%"

    # --- Calculate sysmon graph dimensions ---
    per_core = _state.get("cpu_per_core", [])
    graph_total_w = measure_graph_width(len(per_core))

    # --- Bar extents from dedicated settings (decoupled from text position) ---
    # Offset by this screen's origin so mirrored displays draw in place.
    bar_left = rect.left + rect.width * settings.get("user.mode_indicator_bar_left_x")
    bar_right = rect.left + rect.width * settings.get("user.mode_indicator_bar_right_x")
    # Anchor graph to right edge of bar
    bar_pad = 8
    graph_start_x = bar_right - graph_total_w - bar_pad

    # --- Draw streaming info panel (to the left of the main bar, only when live) ---
    if _state.get("stream_live", False):
        sp_left = rect.left + rect.width * settings.get("user.mode_indicator_stream_panel_left_x")
        sp_right = bar_left - 2  # 2px gap between panels
        sp_w = sp_right - sp_left
        sp_rad = 8

        # Panel background — dark semi-transparent
        c.paint.style = c.paint.Style.FILL
        c.paint.color = "222222cc"
        sp_rect = skia.RoundRect.from_rect(
            Rect(sp_left, rect.top, sp_w, bar_height),
            x=sp_rad, y=sp_rad,
        )
        c.draw_rrect(sp_rect)

        # Purple border
        c.paint.style = c.paint.Style.STROKE
        c.paint.stroke_width = 2
        c.paint.color = "aa44ffcc"
        c.draw_rrect(sp_rect)

        # Stream text — clip to panel bounds
        c.save()
        c.clip_rect(Rect(sp_left, rect.top, sp_w, bar_height))

        c.paint.style = c.paint.Style.FILL
        c.paint.color = "ffffffff"
        c.paint.textsize = 9
        sp_text_x = sp_left + 8
        sp_text_y_top = rect.top + settings.get("user.mode_indicator_text_y")
        sp_text_y_bottom = sp_text_y_top + 11

        viewers = _state.get("stream_viewers", 0)
        title = _state.get("stream_title", "")
        uptime = _state.get("stream_uptime", "")

        # Top row: viewers + scene + uptime
        c.paint.color = "cc88ffff"  # Light purple
        viewers_text = f"{viewers} viewers"
        c.draw_text(viewers_text, sp_text_x, sp_text_y_top)
        scene = _state.get("obs_scene", "")
        if scene:
            viewers_w = c.paint.measure_text(viewers_text)[1].width
            c.paint.color = "aaaaaaff"
            c.draw_text(f"  {scene}", sp_text_x + viewers_w, sp_text_y_top)
        if uptime:
            c.paint.color = "aaaaaaff"
            c.draw_text(uptime, sp_right - 45, sp_text_y_top)

        # Bottom row: stream title
        c.paint.color = "ccccccff"
        c.draw_text(title, sp_text_x, sp_text_y_bottom)

        c.restore()

    # --- Draw top bar FIRST (so circle renders on top) ---
    bar_color = get_bar_color()
    c.paint.style = c.paint.Style.FILL
    c.paint.color = f"#{bar_color}"

    rad = 8
    bx, by, bw, bh = bar_left, rect.top, bar_right - bar_left, bar_height
    # Newer Talon builds removed the Path builder methods
    # (move_to/line_to/arc_to), so build the same rounded-bottom bar as an
    # SVG path instead.
    path = skia.Path.from_svg(
        f"M {bx} {by} "
        f"L {bx + bw} {by} "
        f"L {bx + bw} {by + bh - rad} "
        f"A {rad} {rad} 0 0 1 {bx + bw - rad} {by + bh} "
        f"L {bx + rad} {by + bh} "
        f"A {rad} {rad} 0 0 1 {bx} {by + bh - rad} Z"
    )
    c.draw_path(path)

    # Draw purple border around bar when OBS is streaming/recording
    obs_live = _state.get("obs_streaming", False) or _state.get("obs_recording", False)
    if obs_live:
        c.paint.style = c.paint.Style.STROKE
        c.paint.stroke_width = 3
        c.paint.color = "aa44ffff"  # Purple
        c.paint.shader = None
        c.paint.imagefilter = None
        c.draw_path(path)
        c.paint.style = c.paint.Style.FILL

    # Draw command text on the top line (stacked, smaller text)
    c.paint.shader = None
    c.paint.style = c.paint.Style.FILL
    c.paint.color = "ffffffff"  # White
    c.paint.textsize = 10

    text_y_top = rect.top + settings.get("user.mode_indicator_text_y")
    text_y_bottom = text_y_top + 12

    if cmd_display:
        c.draw_text(cmd_display, text_col1_x, text_y_top)
    if opp_display:
        c.draw_text(opp_display, text_col1_x, text_y_bottom)

    show_usage = settings.get("user.mode_indicator_show_usage")

    # Draw usage + week info (column 2)
    if show_usage:
        if static_text:
            c.draw_text(static_text, text_col2_x, text_y_top)
        c.draw_text(week_text, text_col2_x, text_y_bottom)

    # --- 5-hour gauges (stacked, between text rows, under column 2 only) ---
    # Top line  = utilization   (white bg + green→yellow→red fill, 2 px tall)
    # Bottom line = window elapsed time (teal fill L→R, 1 px tall)
    five_h_pct = max(0, min(100, _state.get("five_hour_percent", 0)))
    five_h_elapsed_pct = max(0, min(100, _state.get("five_hour_elapsed_percent", 0)))
    util_line_y = text_y_top + 1
    util_line_h = 1
    elapsed_line_y = util_line_y + util_line_h
    elapsed_line_h = 2
    line_left = text_col2_x
    line_right = graph_start_x - 4
    line_w = max(0, line_right - line_left)
    if show_usage and line_w > 0:
        c.paint.shader = None
        c.paint.imagefilter = None
        c.paint.style = c.paint.Style.FILL
        # Utilization line
        c.paint.color = "ffffffff"
        c.draw_rect(Rect(line_left, util_line_y, line_w, util_line_h))
        if five_h_pct > 0:
            fill_w = line_w * (five_h_pct / 100.0)
            c.paint.color = usage_color(five_h_pct / 100.0, alpha="ff")
            c.draw_rect(Rect(line_left, util_line_y, fill_w, util_line_h))
        # Elapsed-time line (teal, no bg)
        if five_h_elapsed_pct > 0:
            elapsed_fill_w = line_w * (five_h_elapsed_pct / 100.0)
            c.paint.color = "5ab5a0ff"
            c.draw_rect(Rect(line_left, elapsed_line_y, elapsed_fill_w, elapsed_line_h))

    # --- Draw system monitor bar graph (CPU bars + memory line) ---
    graph_x = graph_start_x + 2
    graph_top = rect.top + 2
    graph_bottom = rect.top + bar_height - 3

    # Store graph bounds for click detection (main screen only — the mouse
    # hover handler is registered on the main canvas alone)
    if track_mouse:
        _graph_left = graph_x
        _graph_top = graph_top
        _graph_bottom = graph_bottom
        _graph_right = graph_x + measure_graph_width(len(per_core))

    draw_graph(
        c,
        x=graph_x,
        top=graph_top,
        bottom=graph_bottom,
        cpu_per_core=per_core,
        mem_percent=_state.get("mem_percent", 0),
        mem_pressure=_state.get("mem_pressure", 0),
        paused=_state.get("sysmon_paused", False),
    )

    # --- Draw circle SECOND (on top of bar) ---
    circle_color = get_mode_color()
    circle_gradient = get_gradient_color(circle_color)
    circle_alpha = get_alpha_color()
    text_color = settings.get("user.mode_indicator_color_text")

    circle_x = circle_center_x
    circle_y = rect.top + min(
        max(settings.get("user.mode_indicator_y") * rect.height, radius),
        rect.height - radius,
    )

    c.paint.shader = skia.Shader.radial_gradient(
        Point2d(circle_x, circle_y), radius, [f"{circle_color}{circle_alpha}", circle_gradient]
    )
    c.paint.imagefilter = ImageFilter.drop_shadow(1, 1, 1, 1, circle_gradient)
    c.paint.style = c.paint.Style.FILL
    c.paint.color = f"{circle_color}{circle_alpha}"
    c.draw_circle(circle_x, circle_y, radius)

    # Draw ring around the indicator (green if parrot is on, red if off)
    c.paint.shader = None
    c.paint.imagefilter = None
    c.paint.style = c.paint.Style.STROKE
    c.paint.stroke_width = 2
    if _state["parrot_on"]:
        c.paint.color = "00aa00ff"  # Green
    else:
        c.paint.color = "aa0000ff"  # Red
    c.draw_circle(circle_x, circle_y, radius)

    # --- Bars below the circle: volume (reserved, no data source yet — see
    # task-d1d8) then RODE mic battery health ---
    bars_w = radius * 2
    bar_h = 3
    bar_gap = 2
    bars_x = circle_x - radius
    volume_bar_y = circle_y + radius - 3  # reserved slot for task-d1d8
    battery_bar_y = volume_bar_y + bar_h + bar_gap

    if _state.get("rode_battery_connected") and _state.get("rode_battery_pct") is not None:
        battery_pct = max(0, min(100, _state["rode_battery_pct"]))
        battery_fill_color = {
            "green": "33cc33ff",
            "amber": "ffaa00ff",
            "red": "ff3333ff",
        }.get(_state.get("rode_battery_color"), "888888ff")

        c.paint.shader = None
        c.paint.imagefilter = None
        c.paint.style = c.paint.Style.FILL
        c.paint.color = "444444ff"
        c.draw_rect(Rect(bars_x, battery_bar_y, bars_w, bar_h))

        fill_w = bars_w * (battery_pct / 100.0)
        c.paint.color = battery_fill_color
        c.draw_rect(Rect(bars_x, battery_bar_y, fill_w, bar_h))

    # Draw circle text: pondering timer or mic name
    pondering_seconds = _state.get("pondering_seconds")
    if pondering_seconds is not None:
        c.paint.shader = None
        c.paint.style = c.paint.Style.FILL
        c.paint.color = "ffffffff"
        c.paint.textsize = 16
        c.paint.font.embolden = True
        text = str(pondering_seconds)
        text_rect = c.paint.measure_text(text)[1]
        c.draw_text(
            text,
            circle_x - text_rect.center.x,
            circle_y - text_rect.center.y,
        )
        c.paint.font.embolden = False
    elif settings.get("user.mode_indicator_show_mic_name"):
        c.paint.shader = None
        c.paint.style = c.paint.Style.FILL
        c.paint.color = text_color
        mic = _state["microphone"]
        text = mic[:2] if mic else ""
        text_rect = c.paint.measure_text(text)[1]
        c.draw_text(
            text,
            circle_x - text_rect.center.x,
            circle_y - text_rect.center.y,
        )

    # --- Draw speak status badge just outside left edge of circle ---
    speak_status = _state.get("speak_status", "idle")
    if speak_status in ("playing", "paused"):
        badge_r = max(radius * 0.44, 6.5)      # circle size (smaller)
        sym_r   = max(radius * 0.585, 9.1)     # symbol content size (unchanged from 30% bump)
        badge_cx = circle_x - radius - badge_r * 0.6
        badge_cy = circle_y

        # Badge fill
        c.paint.shader = None
        c.paint.imagefilter = None
        c.paint.style = c.paint.Style.FILL
        if speak_status == "playing":
            c.paint.color = "5ab5a0ff"  # teal
        else:
            c.paint.color = "f5c518ff"  # yellow
        c.draw_circle(badge_cx, badge_cy, badge_r)

        # Draw symbol as skia paths (no unicode text — not supported)
        c.paint.shader = None
        c.paint.style = c.paint.Style.FILL
        c.paint.color = "000000ff" if speak_status == "paused" else "ffffffff"

        if speak_status == "playing":
            # Right-pointing triangle (SVG: builder methods are gone on new builds)
            tri = sym_r * 0.62
            path = skia.Path.from_svg(
                f"M {badge_cx + tri} {badge_cy} "
                f"L {badge_cx - tri * 0.55} {badge_cy - tri * 0.9} "
                f"L {badge_cx - tri * 0.55} {badge_cy + tri * 0.9} Z"
            )
            c.draw_path(path)
        else:
            # Two vertical bars
            bar_w = sym_r * 0.28
            bar_h = sym_r * 1.1
            gap   = sym_r * 0.22
            c.draw_rect(Rect(badge_cx - gap - bar_w, badge_cy - bar_h / 2, bar_w, bar_h))
            c.draw_rect(Rect(badge_cx + gap,          badge_cy - bar_h / 2, bar_w, bar_h))


def _rect_key(rect) -> tuple:
    return (rect.left, rect.top, rect.width, rect.height)


def show_indicator():
    global canvas, _extra_canvases
    hide_indicator()  # clear any stale canvases before rebuilding
    screen: Screen = ui.main_screen()
    canvas = Canvas.from_screen(screen)
    canvas.register("draw", on_draw)
    canvas.register("mouse", on_mouse)
    # Mirror the bar on every other attached display: same shared state, own
    # canvas and geometry. With a single display this loop adds nothing.
    main_key = _rect_key(screen.rect)
    for other in ui.screens():
        if _rect_key(other.rect) == main_key:
            continue
        extra = Canvas.from_screen(other)
        extra.register("draw", _make_on_draw(other))
        _extra_canvases.append(extra)


def hide_indicator():
    global canvas, _extra_canvases
    if canvas:
        canvas.unregister("draw", on_draw)
        canvas.unregister("mouse", on_mouse)
        canvas.close()
        canvas = None
    for extra in _extra_canvases:
        try:
            extra.close()
        except Exception:
            pass
    _extra_canvases = []


def update_indicator():
    if settings.get("user.mode_indicator_show"):
        if not canvas:
            show_indicator()
        canvas.freeze()
        for extra in _extra_canvases:
            extra.freeze()
        # Keep recall persistent overlay above mode indicator in Z-order.
        try:
            actions.user.recall_raise_overlay()
        except Exception:
            pass
    elif canvas:
        hide_indicator()


def rebuild_indicator():
    """Destroy and recreate the canvas (for screen changes, settings that affect geometry)."""
    if canvas:
        hide_indicator()
    update_indicator()


_redraw_pending = False


def _debounced_redraw():
    """Coalesce redraws — many state writes within the window trigger ONE redraw.
    Canvas draws run on Talon's main thread, so an un-throttled redraw per state write
    stalls the whole app. This caps redraws to ~1 per 100ms regardless of write rate.

    cron.after is safe to schedule from any thread (the state module's in-process
    update() may call this from an OBS/speak daemon thread); the redraw itself runs
    on the cron/main thread."""
    global _redraw_pending
    if _redraw_pending:
        return
    _redraw_pending = True
    cron.after("100ms", _do_redraw)


def _do_redraw():
    global _redraw_pending
    _redraw_pending = False
    update_indicator()


@resource.watch(state_path)
def on_state_change(f):
    """Reload state for EXTERNAL writers only and schedule a coalesced redraw.

    In-process pollers (mode/mic/sysmon/OBS/speak) no longer round-trip through
    this file — they patch _state directly via mode_indicator_state.register_state_sink()
    and call _debounced_redraw(). This watch remains solely for genuinely external
    processes (poll_usage.py week%, ccjuggler.py account/stream status,
    rowing_pacer persistence) that write the JSON from a separate process."""
    global _state
    try:
        data = json.load(f)
        _state.update(data)
    except Exception:
        return
    _debounced_redraw()



def on_update_settings(updated_settings: set[str]):
    if setting_paths & updated_settings:
        rebuild_indicator()


def on_ready():
    registry.register("update_settings", on_update_settings)
    ui.register("screen_change", lambda _: rebuild_indicator())
    # Wire in-process state updates to redraw directly (no file round-trip).
    # mode_indicator_state.update() will now patch _state in place and call
    # _debounced_redraw() instead of writing the JSON on every tick.
    mode_indicator_state.register_state_sink(_state, _debounced_redraw)


app.register("ready", on_ready)
