try:
    import skia as _skia_raw  # PathBuilder is not re-exported by talon.skia
except ImportError:  # test stubs / older Talon: fall back to talon.skia.Path
    _skia_raw = None
import contextlib
import sys

from talon import Module, app, cron, registry, settings, skia, ui
from talon.canvas import Canvas
from talon.screen import Screen
from talon.skia.canvas import Canvas as SkiaCanvas
from talon.skia.imagefilter import ImageFilter
from talon.types.point import Point2d
from talon.ui import Rect

from . import mode_indicator_state
from .sysmon_graph import draw_graph, measure_graph_width


def _compat_clear(paint, attr):
    """Older Talon builds (this laptop's Linux build) raise when a skia paint attribute is set to None."""
    with contextlib.suppress(AttributeError, TypeError):
        setattr(paint, attr, None)


canvas: Canvas = None
mod = Module()


_state = {
    "mode": "",
    "microphone": "",
    "parrot_on": False,
    "command_text": "",
    "opposite_text": "",
    "bar_color_override": None,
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
    "parrot_due": "",
}

PARROT_DUE_COLOR = "f5c518ff"
PARROT_READY_COLOR = "44cc66ff"


mod.setting(
    "mode_indicator_show",
    type=bool,
    default=False,
    desc="If true the mode indicator is shown",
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
mod.setting(
    "mode_indicator_color_friction",
    type=str,
    default="7d0000",
    desc="Color when friction capture mode is active",
)
mod.setting(
    "mode_indicator_ui_scale",
    type=float,
    default=1.0,
    desc="Multiplier for every size in the indicator (text, bar, graphs). 1.0 = unchanged; set per OS in a .talon file",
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
    "user.mode_indicator_ui_scale",
    "user.mode_indicator_bar_left_x",
    "user.mode_indicator_bar_right_x",
    "user.mode_indicator_text_left_x",
    "user.mode_indicator_text_y",
    "user.mode_indicator_stream_panel_left_x",
}


_LINUX = app.platform == "linux"
_RODE_MODULE = __name__.rpartition(".")[0] + ".rode_battery_linux"


def _mic_label(mic: str) -> str:
    """The circle's two letters: RØ for a RØDE mic on Linux, else the name's first two."""
    if not mic:
        return ""
    low = mic.lower()
    if _LINUX and ("wireless go" in low or "rode" in low or "rød" in low):
        return "RØ"
    return mic[:2]


def get_mode_color() -> str:
    """Get color based on current Talon mode (for circle indicator)."""
    if _state["microphone"] == "None":
        return settings.get("user.mode_indicator_color_mute")
    mode = _state["mode"]
    if mode == "sleep":
        return settings.get("user.mode_indicator_color_sleep")
    if mode == "dictation":
        return settings.get("user.mode_indicator_color_dictation")
    if mode == "mixed":
        return settings.get("user.mode_indicator_color_mixed")
    if mode == "command":
        return settings.get("user.mode_indicator_color_command")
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
    r, g, b = tuple(int(color[i : i + 2], 16) for i in (0, 2, 4))
    r, g, b = int(r * factor), int(g * factor), int(b * factor)
    return f"{r:02x}{g:02x}{b:02x}"


def on_draw(c: SkiaCanvas):
    """Draw the indicator, optionally enlarged by user.mode_indicator_ui_scale.

    The scale defaults to 1.0 (macOS unchanged); a Linux-only .talon file raises it.
    """
    ui_scale = float(settings.get("user.mode_indicator_ui_scale") or 1.0)
    rect = ui.main_screen().rect
    if ui_scale == 1.0:
        _draw_indicator(c, rect)
        return
    c.save()
    try:
        c.scale(ui_scale, ui_scale)
        _draw_indicator(
            c,
            Rect(
                rect.left / ui_scale,
                rect.top / ui_scale,
                rect.width / ui_scale,
                rect.height / ui_scale,
            ),
        )
    finally:
        c.restore()


def _draw_indicator(c: SkiaCanvas, rect: Rect):
    screen: Screen = ui.main_screen()
    scale = screen.scale if app.platform != "mac" else 1

    # --- Compute shared geometry ---
    bar_height = settings.get("user.mode_indicator_bar_height") * scale
    radius = settings.get("user.mode_indicator_size") * scale / 2
    circle_center_x = rect.left + min(
        max(settings.get("user.mode_indicator_x") * rect.width, radius),
        rect.width - radius,
    )

    c.paint.textsize = 10
    c.paint.style = c.paint.Style.FILL

    # Both text columns are to the right of the circle
    text_col1_x = rect.width * settings.get("user.mode_indicator_text_left_x")

    # Prepare text content
    command_text = _state["command_text"]
    cmd_display = ""
    if command_text:
        cmd_display = (
            command_text[:17] + "..." if len(command_text) > 20 else command_text
        )

    opposite_text = _state["opposite_text"]
    opp_display = ""
    if opposite_text:
        opp_display = (
            opposite_text[:17] + "..." if len(opposite_text) > 20 else opposite_text
        )

    # --- Calculate sysmon graph dimensions ---
    per_core = _state.get("cpu_per_core", [])
    graph_total_w = measure_graph_width(len(per_core))

    # --- Bar extents from dedicated settings (decoupled from text position) ---
    bar_left = rect.width * settings.get("user.mode_indicator_bar_left_x")
    bar_right = rect.width * settings.get("user.mode_indicator_bar_right_x")
    # Anchor graph to right edge of bar
    bar_pad = 8
    graph_start_x = bar_right - graph_total_w - bar_pad

    # --- Draw streaming info panel (to the left of the main bar, only when live) ---
    if _state.get("stream_live", False):
        sp_left = rect.width * settings.get("user.mode_indicator_stream_panel_left_x")
        sp_right = bar_left - 2  # 2px gap between panels
        sp_w = sp_right - sp_left
        sp_rad = 8

        # Panel background — dark semi-transparent
        c.paint.style = c.paint.Style.FILL
        c.paint.color = "222222cc"
        sp_rect = skia.RoundRect.from_rect(
            Rect(sp_left, rect.top, sp_w, bar_height),
            x=sp_rad,
            y=sp_rad,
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
        sp_text_y_top = settings.get("user.mode_indicator_text_y")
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
    # Newer Talon builds only have skia.PathBuilder; older ones have skia.Path.
    path = _skia_raw.PathBuilder() if _skia_raw else skia.Path()
    arc_to = (
        path.arc_to
        if _skia_raw
        else (
            lambda oval, start, sweep, force=False: path.arc_to_with_oval(
                oval, start, sweep
            )
        )
    )
    path.move_to(bx, by)
    path.line_to(bx + bw, by)
    path.line_to(bx + bw, by + bh - rad)
    arc_to(
        Rect(bx + bw - rad * 2, by + bh - rad * 2, rad * 2, rad * 2),
        0,
        90,
        False,
    )
    path.line_to(bx + rad, by + bh)
    arc_to(
        Rect(bx, by + bh - rad * 2, rad * 2, rad * 2),
        90,
        90,
        False,
    )
    path.close()
    path = path.detach() if _skia_raw else path
    c.draw_path(path)

    # Draw purple border around bar when OBS is streaming/recording
    obs_live = _state.get("obs_streaming", False) or _state.get("obs_recording", False)
    if obs_live:
        c.paint.style = c.paint.Style.STROKE
        c.paint.stroke_width = 3
        c.paint.color = "aa44ffff"  # Purple
        _compat_clear(c.paint, "shader")
        _compat_clear(c.paint, "imagefilter")
        c.draw_path(path)
        c.paint.style = c.paint.Style.FILL

    # Draw command text on the top line (stacked, smaller text)
    _compat_clear(c.paint, "shader")
    c.paint.style = c.paint.Style.FILL
    c.paint.color = "ffffffff"  # White
    c.paint.textsize = 10

    text_y_top = settings.get("user.mode_indicator_text_y")
    text_y_bottom = text_y_top + 12

    if cmd_display:
        c.draw_text(cmd_display, text_col1_x, text_y_top)
    if opp_display:
        c.draw_text(opp_display, text_col1_x, text_y_bottom)

    # --- RØDE battery ticks between the mic circle and the CPU graph (Linux only) ---
    # Read from sys.modules, not imported: editing rode_battery_linux.py then reloads
    # only that file instead of cascading into a reload of this one.
    rode = sys.modules.get(_RODE_MODULE) if _LINUX else None
    if rode is not None:
        try:
            tick_x = circle_center_x + radius + 3
            rode.draw_ticks(
                c,
                tick_x,
                graph_start_x - 3 - tick_x,
                rect.top + 6,
                rect.top + bar_height - 6,
            )
        except Exception as e:
            print(f"[rode_battery_linux] draw failed: {e}")

    # --- Draw system monitor bar graph (CPU bars + memory line) ---
    draw_graph(
        c,
        x=graph_start_x + 2,
        top=rect.top + 2,
        bottom=rect.top + bar_height - 3,
        cpu_per_core=per_core,
        mem_percent=_state.get("mem_percent", 0),
        mem_pressure=_state.get("mem_pressure", 0),
    )

    if _state.get("parrot_due"):
        _draw_parrot_cell(
            c,
            _state["parrot_due"],
            top=rect.top,
            bar_height=bar_height,
            circle_right=circle_center_x + radius,
            graph_left=graph_start_x,
            bar_right=bar_right,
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
        Point2d(circle_x, circle_y),
        radius,
        [f"{circle_color}{circle_alpha}", circle_gradient],
    )
    c.paint.imagefilter = ImageFilter.drop_shadow(1, 1, 1, 1, circle_gradient)
    c.paint.style = c.paint.Style.FILL
    c.paint.color = f"{circle_color}{circle_alpha}"
    c.draw_circle(circle_x, circle_y, radius)

    # Draw ring around the indicator (green if parrot is on, red if off)
    _compat_clear(c.paint, "shader")
    _compat_clear(c.paint, "imagefilter")
    c.paint.style = c.paint.Style.STROKE
    c.paint.stroke_width = 2
    if _state["parrot_on"]:
        c.paint.color = "00aa00ff"  # Green
    else:
        c.paint.color = "aa0000ff"  # Red
    c.draw_circle(circle_x, circle_y, radius)

    # Draw circle text: pondering timer or mic name
    pondering_seconds = _state.get("pondering_seconds")
    if pondering_seconds is not None:
        _compat_clear(c.paint, "shader")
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
        _compat_clear(c.paint, "shader")
        c.paint.style = c.paint.Style.FILL
        c.paint.color = text_color
        mic = _state["microphone"]
        text = _mic_label(mic)
        text_rect = c.paint.measure_text(text)[1]
        c.draw_text(
            text,
            circle_x - text_rect.center.x,
            circle_y - text_rect.center.y,
        )


def _draw_parrot_cell(
    c: SkiaCanvas,
    text: str,
    top: float,
    bar_height: float,
    circle_right: float,
    graph_left: float,
    bar_right: float,
):
    """A pill left of the graph, or just right of the bar when a wide graph leaves no room beside the circle."""
    _compat_clear(c.paint, "shader")
    _compat_clear(c.paint, "imagefilter")
    c.paint.style = c.paint.Style.FILL
    c.paint.textsize = 10
    text_w = c.paint.measure_text(text)[1].width
    w, h, gap = text_w + 12, 16, 4
    x = graph_left - gap - w
    if x < circle_right + gap:
        x = bar_right + gap
    y = top + (bar_height - h) / 2
    c.paint.color = PARROT_READY_COLOR if text == "model ready" else PARROT_DUE_COLOR
    c.draw_rrect(skia.RoundRect.from_rect(Rect(x, y, w, h), x=h / 2, y=h / 2))
    c.paint.color = "000000ff"
    c.draw_text(text, x + 6, y + 12)


def show_indicator():
    global canvas
    screen: Screen = ui.main_screen()
    canvas = Canvas.from_screen(screen)
    canvas.register("draw", on_draw)


def hide_indicator():
    global canvas
    if canvas:
        canvas.unregister("draw", on_draw)
        canvas.close()
        canvas = None


def update_indicator():
    if settings.get("user.mode_indicator_show"):
        if not canvas:
            show_indicator()
        canvas.freeze()
    elif canvas:
        hide_indicator()


def rebuild_indicator():
    """Destroy and recreate the canvas (for screen changes, settings that affect geometry)."""
    if canvas:
        hide_indicator()
    update_indicator()


def on_state_change(data):
    """Receive state pushed in-process by mode_indicator_state and redraw."""
    _state.update(data)
    update_indicator()


def on_update_settings(updated_settings: set[str]):
    if setting_paths & updated_settings:
        rebuild_indicator()


_started = False


def on_ready():
    global _started
    if _started:
        return
    _started = True
    mode_indicator_state.add_listener(on_state_change)
    # The state module notifies only on a change, so after a reload (or when it started
    # first) the mode and microphone would stay blank until the next one.
    on_state_change(mode_indicator_state.snapshot())
    registry.register("update_settings", on_update_settings)
    ui.register("screen_change", lambda _: rebuild_indicator())


app.register("ready", on_ready)
if _LINUX:
    # The Linux build was seen leaving this module unstarted after a hot reload ("ready"
    # did not run again); the macOS build runs a late "ready" registration at once.
    cron.after("2s", on_ready)
