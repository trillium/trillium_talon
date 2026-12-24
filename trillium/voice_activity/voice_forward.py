"""Talon side of the voice tail forwarder: settings, and a cron tick that keeps the child running.

The child (`forward.py`) does all the reading and sending; this file never touches the
network or the tail. docs/voice-activity.md says what is sent.
"""

from pathlib import Path

from talon import Module, app, cron, settings

from . import forward, forward_proc, recorder

mod = Module()
mod.setting(
    "voice_forward_enabled",
    type=bool,
    default=True,
    desc="Send the voice activity tail to the fleet OpenTelemetry listener",
)
mod.setting(
    "voice_forward_url",
    type=str,
    default=forward.DEFAULT_URL,
    desc="OTLP/HTTP logs endpoint of the fleet listener",
)
mod.setting(
    "voice_forward_token_file",
    type=str,
    default=str(forward.DEFAULT_TOKEN_FILE),
    desc="File holding the listener's bearer token. Only the path is ever passed on.",
)

_runner = None


def _argv():
    return forward_proc.child_argv(
        forward_proc.python_path(),
        recorder.directory(),
        settings.get("user.voice_forward_url"),
        Path(settings.get("user.voice_forward_token_file")).expanduser(),
        forward.INTERVAL,
    )


def _tick():
    if settings.get("user.voice_forward_enabled", True) and recorder.enabled():
        _runner.tick()
    else:
        _runner.stop()


def _on_ready():
    global _runner
    _runner = forward_proc.ForwardRunner(_argv, recorder.directory() / "forward.log")
    cron.interval("5s", _tick)


app.register("ready", _on_ready)
