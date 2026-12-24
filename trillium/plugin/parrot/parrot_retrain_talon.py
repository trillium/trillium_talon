"""Talon side of the retrain signal: the mode bar cell, `parrot status` and `parrot model install`.

The trainer address and token file are the clip keeper's settings. Every request is a child process that a 1 s cron tick
polls, so no Talon thread waits on the trainer.
"""

import builtins
import textwrap
import time

from talon import Module, actions, app, cron, settings

from . import parrot_retrain as retrain
from . import parrot_retrain_panel as panel
from .parrot_clips_talon import SPOKEN

mod = Module()

POLL_S = 300  # how often the trainer itself looks at whether a sound is due
STATUS_TIMEOUT_S = 15
INSTALL_TIMEOUT_S = 120  # the install loads both models to check their labels
NOTICE_COLUMNS = 90
_JOB_KEY = "_trillium_parrot_retrain_job"  # survives a hot reload of this file, so the old timer can be cancelled

_status_request = retrain.Request()
_install_request = retrain.Request()
_next_poll = 0.0
_show_status = False  # "parrot status" is waiting for the running request


def _trainer() -> tuple:
    """(url, token file); url is "" on a Mac that sends no clips to a trainer."""
    try:
        url = settings.get("user.parrot_clips_trainer_url")
        token_file = settings.get("user.parrot_clips_trainer_token_file")
    except KeyError:  # Talon raises until the declaring file has finished loading
        return "", ""
    return (url or "").strip(), token_file or ""


def _tell(text: str) -> None:
    # the notice draws each line at full length, and a trainer's refusal runs to several hundred characters
    lines = "\n".join(textwrap.fill(line, NOTICE_COLUMNS) for line in text.splitlines())
    # seconds: ten, or about twenty characters a second for a long one
    actions.user.notify(lines, 1, max(10, len(text) // 20))


def _set_cell(status) -> None:
    actions.user.mode_indicator_set_parrot_due(retrain.cell_text(status, SPOKEN))


def _ask(url: str, token_file: str) -> None:
    global _next_poll
    _next_poll = time.monotonic() + POLL_S
    _status_request.start("status", url, token_file, STATUS_TIMEOUT_S, _on_status)


def _on_status(answer: dict) -> None:
    global _show_status
    status = retrain.signal(answer)
    # an address removed while this was on its way leaves no cell
    _set_cell(status if _trainer()[0] else None)
    if not _show_status:
        return
    _show_status = False
    if status is None:
        code = answer.get("code")
        said = f"answered HTTP {code}" if code else "did not answer"
        _tell(f"parrot status: the trainer {said}")
        return
    panel.show(
        {
            "rows": retrain.table(status, SPOKEN),
            "model_ready": status["model_ready"],
        }
    )


def _on_install(answer: dict) -> None:
    global _next_poll
    code, body = answer.get("code"), answer.get("body") or {}
    if code == 200 and body.get("id") and body.get("sha256"):
        follows = actions.user.parrot_model_follow(body["id"], body["sha256"])
        _tell(f"trainer installed model {body['id']}\n{follows}")
    elif code == 409:
        _tell(f"not installed: {body.get('error') or 'the trainer refused'}")
    elif code:
        _tell(f"not installed: the trainer answered HTTP {code}")
    elif answer.get("timed_out"):
        _tell("no answer from the trainer yet; the install may still finish")
    else:
        _tell("the trainer did not answer; nothing is known to be installed")
    # an answer asked for before the install would put "model ready" back
    _status_request.cancel()
    _next_poll = 0.0


def _tick() -> None:
    _status_request.tick()
    _install_request.tick()
    url, token_file = _trainer()
    if not url:
        _set_cell(None)
        return
    due = time.monotonic() >= _next_poll or _show_status
    if due and not _status_request.busy:
        _ask(url, token_file)


def _start() -> None:
    previous = getattr(builtins, _JOB_KEY, None)
    if previous is not None:
        cron.cancel(previous)
    setattr(builtins, _JOB_KEY, cron.interval("1s", _tick))


app.register("ready", _start)


@mod.action_class
class Actions:
    def parrot_status():
        """Show each parrot sound's line from the trainer: new clips, attempts, near-misses, retries and why it is due"""
        global _show_status
        url, token_file = _trainer()
        if not url:
            _tell("parrot status: no parrot trainer is set on this computer")
            return
        _show_status = True
        if not _status_request.busy:
            _ask(url, token_file)

    def parrot_status_close():
        """Close the parrot status panel"""
        global _show_status
        _show_status = False
        panel.hide()

    def parrot_model_install():
        """Ask the trainer to install the model that passed its comparison"""
        url, token_file = _trainer()
        if not url:
            _tell("no parrot trainer is set on this computer")
            return
        if _install_request.busy:
            _tell("an install is already running")
            return
        _tell("asking the trainer to install")
        _install_request.start(
            "install", url, token_file, INSTALL_TIMEOUT_S, _on_install
        )
