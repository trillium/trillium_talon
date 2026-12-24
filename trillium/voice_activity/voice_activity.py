"""Talon side of the voice activity tail: settings, sessions, key bindings, Handy polling.

docs/voice-activity.md says what is recorded and what each command does.
"""

from talon import Context, Module, actions, app, cron

from . import handy, panel, recorder, summary, tail

mod = Module()
ctx = Context()

mod.setting(
    "voice_activity_enabled",
    type=bool,
    default=True,
    desc="Record counts of voice commands, sounds, key bindings and dictation. No words are kept.",
)
mod.setting(
    "voice_activity_dir",
    type=str,
    default="",
    desc="Folder for the voice activity tail. Empty means ~/.local/state/voice-activity.",
)


def poll_handy() -> None:
    try:
        if recorder.enabled():
            handy.poll(
                recorder.directory(),
                write=lambda when, words, ms: recorder.write_or_raise(
                    "dictation", "handy", when, source="handy", words=words, ms=ms
                ),
            )
    except Exception as ex:
        print(f"[voice_activity] Handy history not read: {type(ex).__name__}")


def _view(start, end, title: str) -> dict:
    events = tail.read(recorder.directory(), start, end)
    return {
        "title": title,
        "start": start,
        "end": end,
        "summary": summary.summarize(events),
    }


def _session_view(found) -> dict:
    start, end, stream, _running = found
    return _view(start, end, "Stream stats" if stream else "Voice stats")


def session_view() -> dict:
    """The newest session, or today when there has been none."""
    found = summary.last_session(recorder.directory())
    return today_view() if found is None else _session_view(found)


def today_view() -> dict:
    return _view(*summary.today(), "Today's voice stats")


def start_session(stream: bool = False) -> None:
    recorder.write("session", "talon", session="start", stream=stream)


def stop_session(stream: bool = False) -> None:
    """End the running session of one kind, the stream's or your own, and show it."""
    found = summary.last_session(recorder.directory(), stream=stream)
    if found is None or not found[3]:
        return
    poll_handy()  # a take from the last few seconds belongs to this session
    recorder.write("session", "talon", session="stop", stream=stream)
    ended = summary.last_session(recorder.directory(), stream=stream)
    panel.show(_session_view(ended))


@mod.action_class
class Actions:
    def voice_stats_start():
        """Start counting a voice stats session"""
        start_session()
        actions.app.notify("Voice stats session started")

    def voice_stats_stop():
        """End your own voice stats session and show its summary"""
        stop_session()

    def voice_stats_show():
        """Show the newest voice stats session"""
        poll_handy()
        panel.show(session_view())

    def voice_stats_today():
        """Show today's voice stats"""
        poll_handy()
        panel.show(today_view())

    def voice_stats_close():
        """Close the voice stats panel"""
        panel.hide()

    def voice_activity_sound(name: str, did: str):
        """Count one sound from a .talon rule that runs no sound action"""
        recorder.sound(name, did)


@ctx.action_class("user")
class StreamSessions:
    def obs_start_stream():
        actions.next()
        try:
            start_session(stream=True)
        except Exception as ex:
            print(f"[voice_activity] stream session not started: {type(ex).__name__}")

    def obs_stop_stream():
        actions.next()
        try:
            stop_session(stream=True)
        except Exception as ex:
            print(f"[voice_activity] stream session not ended: {type(ex).__name__}")


def count_bindings(executor) -> None:
    """Count each key() rule `executor` runs.

    Talon's hotkey system calls `executor.run_hotkey` itself, not the `core.run_hotkey`
    action, so an action override never sees a press.
    """
    # A reload wraps Talon's own method again, not the previous wrap.
    run = getattr(executor.run_hotkey, "_uncounted", executor.run_hotkey)

    # Takes whatever Talon passes: a new argument must not stop every key binding.
    def counted(*args, **kwargs):
        try:
            recorder.button(args[0].trigger)
        except Exception as ex:
            print(f"[voice_activity] could not count a key press: {type(ex).__name__}")
        return run(*args, **kwargs)

    counted._uncounted = run
    executor.run_hotkey = counted


try:
    from talon.scripting import global_executor

    count_bindings(global_executor)
except (
    ImportError,
    AttributeError,
) as ex:  # private to Talon, so an update may move it
    print(f"[voice_activity] key presses are not counted: {type(ex).__name__}")


def _on_ready():
    cron.interval("30s", poll_handy)


app.register("ready", _on_ready)
