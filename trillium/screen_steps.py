"""
screen_steps - Voice command "screen steps" starts the MacBook's screen-step guide.

The runbook (dotfiles docs/SCREEN-STEPS.md) is run by the MacBook's herdr agent,
and the captain starts it by saying "screen steps" to that agent. So the command
submits that phrase to the running agent with `herdr agent prompt`; it does not
start a fresh session, which would not know the runbook or the queue helper.
Talon on the MacBook talks to the MacBook's own herdr server, so no remote hop.
"""

import subprocess

from talon import Module, app, cron, settings

mod = Module()
mod.setting(
    "screen_steps_agent",
    type=str,
    default="screen-steps",
    desc="Name of the herdr agent (herdr agent rename) that runs the screen-step guide",
)

PHRASE = "screen steps"
# Talon.app's GUI PATH lacks /opt/homebrew/bin (same reason as plugin/herder).
HERDR = "/opt/homebrew/bin/herdr"

_pending = None


def prompt_argv(agent: str) -> list[str]:
    return [HERDR, "agent", "prompt", agent, PHRASE]


def _poll() -> None:
    global _pending
    proc, agent = _pending
    if proc.poll() is None:
        cron.after("100ms", _poll)
        return
    _pending = None
    if proc.returncode != 0:
        err = (proc.stderr.read() if proc.stderr else "").strip()
        print(f"[screen_steps] herdr agent prompt {agent} failed: {err}")
        app.notify(
            f"Screen steps: no herdr agent named '{agent}'. "
            "Name the MacBook's agent with `herdr agent rename`."
        )


@mod.action_class
class Actions:
    def screen_steps_start():
        """Tell the MacBook's agent 'screen steps' so it starts the guide"""
        global _pending
        if _pending is not None:
            return
        agent = settings.get("user.screen_steps_agent")
        proc = subprocess.Popen(
            prompt_argv(agent),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        _pending = (proc, agent)
        cron.after("100ms", _poll)
