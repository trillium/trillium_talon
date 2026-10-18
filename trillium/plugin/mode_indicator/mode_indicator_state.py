"""
Mode Indicator State Writer

Detects mode, microphone, and parrot state changes and writes them
to a JSON file. The renderer (mode_indicator.py) watches this file
via @resource.watch() and redraws when it changes.
"""

import json
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from talon import Module, actions, app, cron, registry, scope, settings

# Talon's cron is single-threaded: a blocking subprocess on a cron tick
# stalls every other cron job until it returns. The OBS / speak polls
# below spawn subprocesses with multi-second timeouts, which was the
# dominant source of UI fade-animation stutter. They now run on persistent
# daemon threads (one each) with their own sleep loops — never on the cron
# thread. Persistent (rather than per-tick) threads also avoid spamming
# Talon's "User script started a thread" warning every 2 seconds.
_state_lock = threading.Lock()
_OBS_POLL_INTERVAL = 2.0  # seconds
_SPEAK_POLL_INTERVAL = 2.0  # seconds

STATE_FILE = Path(__file__).parent / "mode_indicator_state.json"

# ── In-process redraw + throttled file write ─────────────────────────
# Historically every state change did a same-process file round-trip:
# update() -> _flush() wrote the JSON -> mode_indicator's @resource.watch
# read it back and redrew, on Talon's MAIN THREAD. With the sysmon poll
# pushing a fresh 10-element cpu_per_core list ~every second (plus a 500ms
# mic poll), that produced hundreds of thousands of file writes + reparse +
# redraws and stalled the whole app.
#
# Now: in-process updates push straight into the renderer via a registered
# callback (borrowing rowing_pacer.py's `mi.canvas.freeze()` direct-redraw
# idiom), and the JSON file is written on a throttle — it exists only for
# EXTERNAL scripts (poll_usage.py, ccjuggler.py, rowing_pacer's persistence)
# and boot persistence, neither of which needs sub-second freshness.
_redraw_callback = None          # set by mode_indicator.register_state_sink()
_state_sink = None               # the renderer's live _state dict, patched in place
_flush_pending = False           # a throttled file write is already scheduled
_FLUSH_THROTTLE_MS = 1000        # cap on-disk writes to ~1/sec


def register_state_sink(sink_dict, redraw_fn):
    """Wire the renderer to this state module (called once from mode_indicator).

    ``sink_dict`` is mode_indicator._state, patched in place on every change so
    the renderer never has to re-read the JSON file. ``redraw_fn`` is a
    coalesced redraw request. Both avoid the same-process file round-trip."""
    global _redraw_callback, _state_sink
    _state_sink = sink_dict
    _redraw_callback = redraw_fn

mod = Module()
mod.setting(
    "week_reset_day",
    type=int,
    default=3,
    desc="Day of week the usage limit resets (0=Mon, 1=Tue, 2=Wed, 3=Thu, 4=Fri, 5=Sat, 6=Sun)",
)
mod.setting(
    "week_reset_hour",
    type=int,
    default=12,
    desc="Hour of day the usage limit resets (0-23, e.g. 12=noon, 20=8pm)",
)

_state = {
    "mode": "",
    "microphone": "",
    "parrot_on": False,
    "command_text": "",
    "opposite_text": "",
    "bar_color_override": None,
    # week_percent / week_remaining are now written by poll_usage.py (API-driven,
    # clamped to subscription end when applicable). Intentionally not in this dict
    # so _flush() never overwrites the values the poller put on disk.
    "cpu_per_core": [],
    "mem_percent": 0,
    "mem_pressure": 0,
    "pondering_seconds": None,
    "obs_streaming": False,
    "obs_recording": False,
    "obs_scene": "",
    "sysmon_paused": False,
    "speak_status": "idle",  # "idle" | "playing" | "paused"
    "circle_override_color": None,  # hex str (no #) or None — transient failure flash
    "rode_battery_connected": False,
    "rode_battery_pct": None,
    "rode_battery_color": "unknown",  # "green" | "amber" | "red" | "unknown"
}


def _week_bounds():
    """Return (last_reset, next_reset) bracketing now, based on settings."""
    day = settings.get("user.week_reset_day")
    hour = settings.get("user.week_reset_hour")
    now = datetime.now()
    days_since = (now.weekday() - day) % 7
    last_reset = now.replace(hour=hour, minute=0, second=0, microsecond=0) - timedelta(
        days=days_since
    )
    if last_reset > now:
        last_reset -= timedelta(weeks=1)
    next_reset = last_reset + timedelta(weeks=1)
    return last_reset, next_reset


def get_week_percent() -> int:
    """Get percentage of week elapsed since last reset to next reset."""
    now = datetime.now()
    start, end = _week_bounds()
    elapsed = (now - start).total_seconds()
    total = (end - start).total_seconds()
    return int(elapsed / total * 100)


def get_week_remaining() -> str:
    """Get remaining time until next reset as 'Xd Yh' or 'Xh Ym'."""
    now = datetime.now()
    _, end = _week_bounds()
    remaining = int((end - now).total_seconds())
    if remaining <= 0:
        return "0h"
    days = remaining // 86400
    hours = (remaining % 86400) // 3600
    minutes = (remaining % 3600) // 60
    if days > 0:
        return f"{days}d{hours}h"
    return f"{hours}h{minutes}m"


def update(**kwargs):
    """Merge changes into state, push to the renderer, and throttle a disk flush.

    Safe to call from background threads (OBS / speak polls run off-cron) —
    _state_lock serializes read-modify-write of the dict.

    In-process changes now redraw via a DIRECT in-memory callback instead of
    the old file round-trip: the renderer's _state dict is patched in place and
    a coalesced redraw is requested. The JSON file is written on a throttle
    (~1/sec) purely for external scripts + boot persistence."""
    with _state_lock:
        changed = False
        for key, value in kwargs.items():
            if key in _state and _state[key] != value:
                _state[key] = value
                # Mirror straight into the renderer's live dict so it never
                # needs to re-read the file for in-process updates.
                if _state_sink is not None:
                    _state_sink[key] = value
                changed = True
        if not changed:
            return

    # Outside the lock: request a redraw and a throttled flush. Both are
    # idempotent/coalescing, so racing callers just no-op.
    if _redraw_callback is not None:
        try:
            _redraw_callback()
        except Exception:
            pass
    _schedule_flush()


def _clear_failure():
    """Clear the failure flash — called by cron.after from mode_indicator_flash_failure."""
    update(circle_override_color=None)


def _schedule_flush():
    """Coalesce disk writes — many updates within the window trigger ONE write.

    The file is only consumed by external processes (poll_usage.py, ccjuggler.py)
    and boot persistence, so ~1/sec freshness is plenty. cron.after is safe to
    schedule from any thread; the write itself runs on the cron/main thread."""
    global _flush_pending
    if _flush_pending:
        return
    _flush_pending = True
    cron.after(f"{_FLUSH_THROTTLE_MS}ms", _do_flush)


def _do_flush():
    global _flush_pending
    _flush_pending = False
    _flush()


def _flush():
    """Write current state to JSON file, preserving keys set by external scripts."""
    # Read existing file to preserve externally-managed keys
    try:
        on_disk = json.loads(STATE_FILE.read_text())
    except Exception:
        on_disk = {}
    with _state_lock:
        on_disk.update(_state)
    with open(STATE_FILE, "w") as f:
        json.dump(on_disk, f, indent=2)


def _on_update_contexts():
    modes = scope.get("mode")
    if "sleep" in modes:
        mode = "sleep"
    elif "dictation" in modes:
        if "command" in modes:
            mode = "mixed"
        else:
            mode = "dictation"
    elif "command" in modes:
        mode = "command"
    else:
        mode = "other"

    tags = scope.get("tag", [])
    parrot_on = "user.parrot_on" in tags

    update(mode=mode, parrot_on=parrot_on)

    # Persist mode state for restoration on next boot/crash
    _save_mode_state(modes, tags)


# ── Mode persistence across boots ────────────────────────────────────

_MODE_STATE_FILE = Path.home() / ".talon" / "mode_state.json"
_last_saved_modes = None
_last_saved_tags = None


def _save_mode_state(modes, tags):
    """Save current mode and tags to disk, but only when they change."""
    global _last_saved_modes, _last_saved_tags
    modes_key = tuple(sorted(modes)) if modes else ()
    tags_to_save = tuple(t for t in (tags or []) if t in ("user.parrot_on",))

    if modes_key == _last_saved_modes and tags_to_save == _last_saved_tags:
        return

    _last_saved_modes = modes_key
    _last_saved_tags = tags_to_save

    try:
        state = {
            "modes": list(modes_key),
            "tags": list(tags_to_save),
        }
        _MODE_STATE_FILE.write_text(json.dumps(state))
    except Exception:
        pass


def _poll_microphone():
    try:
        microphone = actions.sound.active_microphone()
    except Exception:
        microphone = "unknown"
    update(microphone=microphone)


def _poll_week_percent():
    update(week_percent=get_week_percent(), week_remaining=get_week_remaining())


RODE_BATTERY_FILE = Path.home() / "code" / "rode-battery" / "state" / "latest.json"


def _poll_rode_battery():
    """Read the rode-battery daemon's latest reading and merge the first
    connected channel's level into state. rode-battery (a separate launchd
    daemon, com.trillium.rode-battery) polls the RODE Connect window itself —
    this just reads its output file, same pattern as _poll_sysmon below."""
    try:
        data = json.loads(RODE_BATTERY_FILE.read_text())
        channel = next(
            (c for c in data.get("channels", []) if c.get("connected")), None
        )
        if channel:
            update(
                rode_battery_connected=True,
                rode_battery_pct=channel.get("pct"),
                rode_battery_color=channel.get("color", "unknown"),
            )
        else:
            update(rode_battery_connected=False, rode_battery_pct=None, rode_battery_color="unknown")
    except Exception:
        update(rode_battery_connected=False, rode_battery_pct=None, rode_battery_color="unknown")


SYSMON_STATS = Path.home() / "code" / "system-monitor" / "data" / "stats.json"

# ── OBS streaming/recording status ──────────────────────────────────
# TODO: This polls OBS websocket every 2s even when not streaming.
#   Ideally we'd only poll when OBS is actually running, or switch to
#   an event-driven approach (OBS websocket supports event subscriptions).
#   The scene name fetch was added here for convenience but adds to the
#   polling overhead. Consider: start/stop polling based on OBS process
#   presence, or use a persistent websocket connection with event callbacks
#   instead of repeated subprocess spawns.

import subprocess

_OBS_POLL_SCRIPT = '''
import json, subprocess
try:
    pw = subprocess.run(
        ["security", "find-generic-password", "-s", "obs-websocket", "-w"],
        capture_output=True, text=True, timeout=3,
    ).stdout.strip()
    import obsws_python as obs
    cl = obs.ReqClient(host="localhost", port=4455, password=pw, timeout=2)
    s = cl.get_stream_status()
    r = cl.get_record_status()
    sc = cl.get_current_program_scene()
    print(json.dumps({"streaming": s.output_active, "recording": r.output_active, "scene": sc.scene_name}))
except Exception:
    print(json.dumps({"streaming": False, "recording": False, "scene": ""}))
'''


SPEAK_BIN = str(Path.home() / "code" / "speak" / "bin" / "speak")
_SPEAK_ENV = {
    **{k: v for k, v in __import__("os").environ.items()},
    "PATH": "/opt/homebrew/bin:/opt/homebrew/sbin:/Users/trilliumsmith/.local/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
}


def _poll_speak_status_once():
    """One iteration of the speak-daemon poll — runs on _speak_thread."""
    try:
        result = subprocess.run(
            [SPEAK_BIN, "--queue"],
            capture_output=True, text=True, timeout=0.5,
            env=_SPEAK_ENV,
        )
        data = json.loads(result.stdout)
        if data.get("paused"):
            status = "paused"
        elif data.get("playing"):
            status = "playing"
        else:
            status = "idle"
    except Exception:
        status = "idle"
    update(speak_status=status)


def _speak_poll_loop():
    """Long-lived worker: poll speak daemon every _SPEAK_POLL_INTERVAL seconds."""
    while True:
        try:
            _poll_speak_status_once()
        except Exception:
            pass
        time.sleep(_SPEAK_POLL_INTERVAL)


def _poll_obs_status_once():
    """One iteration of the OBS poll — runs on _obs_thread."""
    try:
        result = subprocess.run(
            ["/Users/trilliumsmith/.pyenv/versions/3.13.1/bin/python3", "-c", _OBS_POLL_SCRIPT],
            capture_output=True, text=True, timeout=5,
        )
        if result.returncode == 0 and result.stdout.strip():
            data = json.loads(result.stdout.strip())
            update(
                obs_streaming=data.get("streaming", False),
                obs_recording=data.get("recording", False),
                obs_scene=data.get("scene", ""),
            )
        else:
            update(obs_streaming=False, obs_recording=False, obs_scene="")
    except Exception:
        update(obs_streaming=False, obs_recording=False, obs_scene="")


def _obs_poll_loop():
    """Long-lived worker: poll OBS every _OBS_POLL_INTERVAL seconds."""
    while True:
        try:
            _poll_obs_status_once()
        except Exception:
            pass
        time.sleep(_OBS_POLL_INTERVAL)


_sysmon_paused: bool = False


def _poll_sysmon():
    """Read system monitor stats and merge CPU per-core + memory into state."""
    if _sysmon_paused:
        return
    try:
        data = json.loads(SYSMON_STATS.read_text())
        cpu = data.get("cpu", {})
        mem = data.get("memory", {})
        per_core = cpu.get("per_core", [])
        mem_percent = mem.get("percent", 0)
        mem_pressure = mem.get("pressure", 0)
        update(
            cpu_per_core=per_core,
            mem_percent=mem_percent,
            mem_pressure=mem_pressure,
        )
    except Exception:
        pass


def _load_persisted_state():
    """Restore user-toggled persistent flags from disk before the first _flush().

    Without this, module-level defaults (_sysmon_paused=False, _state[...]=False)
    clobber whatever the previous session wrote. Currently only sysmon_paused —
    other keys are live-polled or set per-session and don't need restoration.
    """
    global _sysmon_paused
    try:
        on_disk = json.loads(STATE_FILE.read_text())
    except Exception:
        return
    paused = bool(on_disk.get("sysmon_paused", False))
    _sysmon_paused = paused
    _state["sysmon_paused"] = paused


def on_ready():
    # Flush initial state. week_percent / week_remaining are now poll_usage.py's
    # responsibility (API-driven, subscription-clamped) — we don't seed or poll
    # them here anymore. The calendar helpers (_week_bounds, get_week_percent,
    # get_week_remaining, _poll_week_percent) are kept available below in case a
    # future feature needs a calendar-based countdown, but they no longer run.
    _load_persisted_state()
    _state["circle_override_color"] = None  # clear any stale failure flash from previous crash
    _flush()

    registry.register("update_contexts", _on_update_contexts)
    # Mic poll stays fast but is change-gated by update() (only redraws when the
    # active microphone actually changes). Sysmon slowed 1s -> 3s: it pushes a
    # full cpu_per_core list that changes almost every tick, so it was the single
    # biggest driver of redraws; 3s is plenty for an ambient CPU graph.
    cron.interval("500ms", _poll_microphone)
    cron.interval("3s", _poll_sysmon)
    cron.interval("5s", _poll_rode_battery)

    # OBS and speak polls run on persistent daemon threads (NOT cron) so a
    # slow subprocess never blocks the cron scheduler. Two startup warnings
    # from Talon's "User script started a thread" check are expected and
    # one-time; after that these threads run silently for the session.
    threading.Thread(target=_obs_poll_loop, daemon=True, name="poll-obs").start()
    threading.Thread(target=_speak_poll_loop, daemon=True, name="poll-speak").start()


app.register("ready", on_ready)


@mod.action_class
class Actions:
    def mode_indicator_set_command_text(last_command: str, opposite_command: str = ""):
        """Set the last command and opposite command text for the mode indicator"""
        update(command_text=last_command, opposite_text=opposite_command)

    def mode_indicator_set_color(color: str):
        """Set a color override for the top bar (e.g., 'ff0000' for red). Circle keeps mode color."""
        update(bar_color_override=color)

    def mode_indicator_clear_color():
        """Clear the bar color override and return to normal mode-based coloring"""
        update(bar_color_override=None)

    def mode_indicator_set_pondering(seconds: int):
        """Set the pondering timer display in the circle"""
        update(pondering_seconds=seconds)

    def mode_indicator_clear_pondering():
        """Clear the pondering timer from the circle"""
        update(pondering_seconds=None)

    def mode_indicator_pause_sysmon():
        """Pause the performance bar (stop CPU/mem polling and log writes)"""
        global _sysmon_paused
        _sysmon_paused = True
        update(sysmon_paused=True)

    def mode_indicator_resume_sysmon():
        """Resume the performance bar polling"""
        global _sysmon_paused
        _sysmon_paused = False
        update(sysmon_paused=False)

    def mode_indicator_toggle_sysmon():
        """Toggle the performance bar polling on/off"""
        global _sysmon_paused
        _sysmon_paused = not _sysmon_paused
        update(sysmon_paused=_sysmon_paused)

    def mode_indicator_flash_failure(message: str = ""):
        """Flash the circle orange-red for 800ms to signal a command failure."""
        update(circle_override_color="ff4400")
        cron.after("800ms", _clear_failure)
