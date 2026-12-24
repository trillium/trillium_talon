"""Talon side of parrot clips: settings, 'parrot missed [<sound>]', 'parrot practice <sound>', kill switch."""

import contextlib
import logging

from talon import Context, Module, actions, app, cron, settings

from .parrot_clips import service
from .parrot_clips_send import DEFAULT_TOKEN_FILE

mod = Module()
ctx = Context()

mod.setting(
    "parrot_clips_enabled",
    type=bool,
    default=True,
    desc="Kill switch: keep a short RAM audio buffer and save clips around mouth sounds",
)
mod.setting(
    "parrot_clips_dir",
    type=str,
    default="",
    desc="Clip folder; empty = ~/.talon/parrot_clips",
)
mod.setting(
    "parrot_clips_buffer_seconds",
    type=float,
    default=5.0,
    desc="RAM-only rolling buffer length",
)
mod.setting(
    "parrot_clips_missed_seconds",
    type=float,
    default=5.0,
    desc="Audio saved by 'parrot missed'",
)
mod.setting(
    "parrot_clips_power_floor",
    type=float,
    default=20.0,
    desc="Frame power that counts as a sound event",
)
mod.setting(
    "parrot_clips_max_mb",
    type=float,
    default=200.0,
    desc="Clip folder size cap; oldest auto clips go first",
)
mod.setting(
    "parrot_clips_max_age_days",
    type=float,
    default=30.0,
    desc="Clips older than this are pruned",
)
mod.setting("parrot_clips_max_clips", type=int, default=2000, desc="Clip count cap")
mod.setting(
    "parrot_clips_trainer_url",
    type=str,
    default="",
    desc="Parrot trainer address, http://host:port; empty = clips stay on this Mac",
)
mod.setting(
    "parrot_clips_trainer_token_file",
    type=str,
    default=DEFAULT_TOKEN_FILE,
    desc="File holding the trainer's bearer token, if it asks for one",
)
mod.setting(
    "parrot_clips_send_auto_sample",
    type=float,
    default=0.1,
    desc="Share (0 to 1) of ordinary automatic clips sent as everyday negatives",
)
mod.setting(
    "parrot_clips_teach_seconds",
    type=float,
    default=60.0,
    desc="How long 'parrot teach new' and 'parrot practice' keep every sound as one batch",
)

mod.tag(
    "parrot_practicing",
    desc="A 'parrot teach new' or 'parrot practice' batch is open: sounds are recorded but run no action",
)

mod.list(
    "parrot_missed_sound",
    desc="Spoken sound names -> parrot model labels (clip folder names)",
)

SOUNDS = {
    "click": "alviolar_tongue_click",
    "tongue click": "alviolar_tongue_click",
    "kitty": "kitty_cmere_tongue_click",
    "pop": "lip_pop",
    "lip pop": "lip_pop",
    "hiss": "hiss_sound",
    "shh": "shh_sound",
    "oink": "piggy_oink_sound",
    "clap": "clapping_in_front_of_myself",
}
ctx.lists["user.parrot_missed_sound"] = SOUNDS

SPOKEN = {label: name for name, label in reversed(SOUNDS.items())}
REPORT_GRACE_S = 2.5  # an event opened just before the time limit can run 2 s past it

_practice_report = [None]  # (batch, cron job) of the running practice batch
_runtime_off = [False]  # voice kill switch, on top of the setting
_sample_rate = [16000]


DEFAULTS = {
    "user.parrot_clips_enabled": True,
    "user.parrot_clips_dir": "",
    "user.parrot_clips_buffer_seconds": 5.0,
    "user.parrot_clips_missed_seconds": 5.0,
    "user.parrot_clips_power_floor": 20.0,
    "user.parrot_clips_max_mb": 200.0,
    "user.parrot_clips_max_age_days": 30.0,
    "user.parrot_clips_max_clips": 2000,
    "user.parrot_clips_trainer_url": "",
    "user.parrot_clips_trainer_token_file": DEFAULT_TOKEN_FILE,
    "user.parrot_clips_send_auto_sample": 0.1,
    "user.parrot_clips_teach_seconds": 60.0,
}

_configured = [False]  # True once every setting was read for real
_hooked = [False]
_retries = [0]
_quiet_job = [None]  # the timer that lets the sounds run their actions again


def _get(name: str):
    """A setting, or its default. Talon raises KeyError before the module that
    declares it has finished loading."""
    try:
        value = settings.get(name)
    except Exception:
        _configured[0] = False
        return DEFAULTS[name]
    return DEFAULTS[name] if value is None else value


def apply_settings(*_args) -> None:
    """Configure the clip service. Safe to call any time, any number of times."""
    from pathlib import Path

    try:
        _configured[0] = True  # _get() clears this if any read falls back
        root = _get("user.parrot_clips_dir") or str(
            Path.home() / ".talon" / "parrot_clips"
        )
        service.configure(
            enabled=bool(_get("user.parrot_clips_enabled")) and not _runtime_off[0],
            root=root,
            sample_rate=_sample_rate[0],
            buffer_seconds=_get("user.parrot_clips_buffer_seconds"),
            power_floor=_get("user.parrot_clips_power_floor"),
            max_mb=_get("user.parrot_clips_max_mb"),
            max_age_days=_get("user.parrot_clips_max_age_days"),
            max_clips=_get("user.parrot_clips_max_clips"),
            missed_seconds=_get("user.parrot_clips_missed_seconds"),
            trainer_url=_get("user.parrot_clips_trainer_url"),
            token_file=_get("user.parrot_clips_trainer_token_file"),
            auto_sample=_get("user.parrot_clips_send_auto_sample"),
            teach_seconds=_get("user.parrot_clips_teach_seconds"),
        )
    except Exception:
        _configured[0] = False
        logging.exception("[parrot_clips] configure failed")
    if not service.enabled:
        _give_sounds_back()


def _give_sounds_back() -> None:
    job, _quiet_job[0] = _quiet_job[0], None
    if job is not None:
        cron.cancel(job)
    ctx.tags = []


def _only_record_sounds(seconds: float) -> None:
    """Sounds made in the next `seconds` run no action. A click would otherwise repeat the
    phrase that opened the batch, and so open another one."""

    def over() -> None:
        _quiet_job[0] = None
        ctx.tags = []

    _give_sounds_back()
    ctx.tags = ["user.parrot_practicing"]
    # A sound begun in the last moment belongs to the batch and can fire until its clip is cut off.
    wait_ms = int((seconds + 2 * service.EVENT_S) * 1000)
    _quiet_job[0] = cron.after(f"{wait_ms}ms", over)


def ensure_configured() -> None:
    """Lazy, retry-safe: configure with real settings if that has not worked yet."""
    if not _configured[0]:
        apply_settings()


def _hook_settings(*_args) -> None:
    """Runs once Talon is ready (or on the first retry): settings now exist."""
    ensure_configured()
    if _hooked[0] or not _configured[0]:
        return
    try:
        for name in DEFAULTS:
            settings.register(name, apply_settings)
        _hooked[0] = True
    except Exception:
        logging.exception("[parrot_clips] could not watch settings")


def _retry() -> None:
    _hook_settings()
    if not (_configured[0] and _hooked[0]) and _retries[0] < 10:
        _retries[0] += 1
        with contextlib.suppress(Exception):
            cron.after("2s", _retry)


def start(sample_rate: int) -> None:
    """Called by parrot_integration at import. Reads no settings: they do not
    exist until this module has finished loading."""
    _sample_rate[0] = int(sample_rate)
    try:
        app.register("ready", _hook_settings)
        cron.after("2s", _retry)
    except Exception:
        logging.exception("[parrot_clips] could not defer configure")


def _report_practice(batch: str, sound: str) -> None:
    count = service.practice_counts.get(batch, 0)
    noun = "clip" if count == 1 else "clips"
    actions.user.notify(f"practice: kept {count} {SPOKEN.get(sound, sound)} {noun}", 1)


def _schedule_report(batch: str, sound: str, seconds: float) -> None:
    job = cron.after(f"{int(seconds * 1000)}ms", lambda: _report_practice(batch, sound))
    _practice_report[0] = (batch, job)


def _cancel_report(batch: str) -> None:
    if _practice_report[0] and _practice_report[0][0] == batch:
        cron.cancel(_practice_report[0][1])
        _practice_report[0] = None


@mod.action_class
class Actions:
    def parrot_missed(sound: str = ""):
        """Save the last few seconds of mic audio from RAM as a sound that should have registered"""
        ensure_configured()
        if not service.enabled:
            actions.user.notify("parrot clips are off", 1)
            return
        ok = service.mark_missed(sound or None)
        actions.user.notify(
            (
                f"kept {sound or 'unlabeled'}"
                if ok
                else "nothing to keep (queue full or no audio yet)"
            ),
            1,
        )

    def parrot_wrong():
        """Mark the last sound that fired as a false fire and keep its clip for the trainer"""
        ensure_configured()
        if not service.enabled:
            actions.user.notify("parrot clips are off", 1)
            return
        pattern = service.mark_wrong()
        actions.user.notify(
            (
                f"marked {pattern} as a false fire"
                if pattern
                else "no fired sound to mark"
            ),
            1,
        )

    def parrot_teach_new():
        """Keep every sound made in the next minute as one batch of a new sound"""
        ensure_configured()
        if not service.enabled:
            actions.user.notify("parrot clips are off", 1)
            return
        service.start_teach()
        _only_record_sounds(service.teach_seconds)
        seconds = int(_get("user.parrot_clips_teach_seconds"))
        actions.user.notify(f"teaching: make the new sound for {seconds} s", 1)

    def parrot_practice(sound: str):
        """Keep every sound made in the next minute as labeled clips of one sound"""
        ensure_configured()
        batch = service.start_practice(sound)
        if batch is None:
            actions.user.notify("parrot clips are off", 1)
            return
        seconds = service.teach_seconds
        _only_record_sounds(seconds)
        _schedule_report(batch, sound, seconds + REPORT_GRACE_S)
        actions.user.notify(
            f"practice: make the {SPOKEN.get(sound, sound)} sound for {int(seconds)} s",
            1,
        )

    def parrot_practice_stop():
        """End the running practice batch early and show its count"""
        stopped = service.stop_practice()
        if stopped is None:
            actions.user.notify("no practice running", 1)
            return
        _give_sounds_back()
        _cancel_report(stopped[0])
        _schedule_report(*stopped, 0.5)  # after the worker saves what is queued

    def parrot_practice_discard():
        """Mark the last practice batch as not to be used for training"""
        ensure_configured()
        if not service.enabled:
            actions.user.notify("parrot clips are off", 1)
            return
        if service.last_practice is None:
            actions.user.notify("no practice batch to discard", 1)
            return
        # Only a practice batch still running gives the sounds back, even if the discard then
        # fails; a later "parrot teach new" batch keeps them.
        if service.stop_practice() is not None:
            _give_sounds_back()
        discarded = service.discard_practice()
        if discarded is None:
            actions.user.notify("discard did not go through, say it again", 1)
            return
        batch, sound = discarded
        _cancel_report(batch)
        actions.user.notify(f"discarded the {SPOKEN.get(sound, sound)} practice", 1)

    def parrot_clips_on():
        """Turn parrot clip capture on"""
        _runtime_off[0] = False
        apply_settings()

    def parrot_clips_off():
        """Turn parrot clip capture off and drop the RAM buffer"""
        _runtime_off[0] = True
        apply_settings()
