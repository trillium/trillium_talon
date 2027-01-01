"""Talon side of following the trainer's installed model: settings, the once-a-minute poll, `parrot model`, `parrot model back`.

The network work runs on one reused worker thread and leaves a verified model.next.pkl; the swap and the reload happen
on the cron thread, so the parrot system is only ever replaced from one place and once per model.
"""

import builtins
import logging
import os
import queue
import threading
from pathlib import Path

from talon import Module, app, cron, settings

from . import parrot_model_update as upd
from .parrot_clips_send import DEFAULT_TOKEN_FILE, read_token

mod = Module()

DEFAULT_TRAINER_URL = "http://mini0:8750"

mod.setting(
    "parrot_model_trainer_url",
    type=str,
    default=DEFAULT_TRAINER_URL,
    desc="Parrot trainer to follow for the installed model; empty turns following off",
)
mod.setting(
    "parrot_model_poll_seconds",
    type=int,
    default=60,
    desc="Seconds between asking the trainer which model is installed",
)

PARROT_HOME = Path(os.path.dirname(os.path.realpath(__file__)))
# trillium/plugin/parrot -> the repo root, where this Mac's .talon files live
TALON_ROOTS = (PARROT_HOME.parents[2],)
TICK_SECONDS = 5


class _Worker:
    """One daemon thread, started by the first submit, that runs submitted calls in order.

    Every poll reuses it because Talon logs a stack-trace warning for each thread a user script starts. It is not a
    ThreadPoolExecutor because Python's exit waits for that pool's running call, so a poll waiting out an unreachable
    trainer's timeout would hold up Talon's quit. Started from the cron thread, it holds the cron job's resource context.
    """

    def __init__(self, name):
        self._name = name
        self._calls = queue.SimpleQueue()
        self._thread = None

    def submit(self, fn, *args):
        self._calls.put((fn, args))
        # a call that raised past _poll's handlers ended the thread; the next poll gets a new one
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(
                target=self._run, daemon=True, name=self._name
            )
            self._thread.start()

    def stop(self):
        """The thread ends once the call it is running, if any, returns."""
        self._calls.put(None)

    def _run(self):
        while (call := self._calls.get()) is not None:
            fn, args = call
            fn(*args)


_lock = threading.Lock()
_fetching = False
_pending = None  # upd.Installed whose verified file is waiting as model.next.pkl
_refused = set()  # (id, patterns.json mtime): told once, not downloaded again until patterns.json changes
_JOB_KEY = "_trillium_parrot_model_job"  # survives a hot reload of this file, so the old timer can be cancelled
_WORKER_KEY = "_trillium_parrot_model_worker"  # likewise, so the old load's poll thread can be stopped
_worker = _Worker("parrot-model-poll")
_since_poll = float("inf")  # the first tick after start() polls at once
_loaded_sha = None  # sha256 of the model.pkl the running parrot system was built from; None while no system runs
_reload_wanted = (
    False  # the installed bytes were adopted and differ from what is loaded
)


def _updater():
    try:
        url = settings.get("user.parrot_model_trainer_url")
    except KeyError:
        # parrot_integration starts the system while this file is still loading, and Talon raises KeyError for a
        # setting until the file declaring it has finished loading. Uncaught, it failed parrot_integration's import
        # and the repeater's, which imports it, on every Talon start.
        url = DEFAULT_TRAINER_URL
    url = (url or "").strip()
    if not url:
        return None
    return upd.Updater(
        PARROT_HOME,
        url,
        PARROT_HOME / "patterns.json",
        TALON_ROOTS,
        token=read_token(_token_file()),
    )


def _token_file() -> str:
    """The clip keeper's setting, not one of the updater's own: the trainer takes one token for clips and models alike."""
    try:
        token_file = settings.get("user.parrot_clips_trainer_token_file")
    except KeyError:
        # declared by parrot_clips_talon, which Talon may not have finished loading yet (see _updater)
        token_file = None
    return DEFAULT_TOKEN_FILE if token_file is None else token_file


def _patterns_stamp():
    try:
        return (PARROT_HOME / "patterns.json").stat().st_mtime_ns
    except OSError:
        return None


def _tell(title, body):
    logging.warning(f"[parrot] {title}: {body}")
    try:
        app.notify(title, body)
    except Exception:
        logging.exception("[parrot] could not show a notification")


def _poll(updater):
    """Worker thread: ask, and if the installed model is new and fits, download it."""
    global _fetching, _pending, _reload_wanted
    try:
        inst = updater.installed()
        key = (inst.id, _patterns_stamp())
        if updater.declined(inst) or key in _refused:
            return
        try:
            if updater.fetch_candidate(inst) is not None:
                with _lock:
                    _pending = inst
            else:
                adopted = updater.state().get("sha256")
                with _lock:
                    if adopted != _loaded_sha:  # also true while no system runs (None)
                        _reload_wanted = True
        except upd.UpdateError as exc:
            _refused.add(key)
            _tell(f"Parrot model {inst.id} not installed", str(exc))
    except upd.Unreachable as exc:
        logging.debug(f"[parrot] trainer gave nothing new: {exc}")
    except Exception:
        logging.exception("[parrot] model update failed; keeping the current model")
    finally:
        with _lock:
            _fetching = False


def _tick():
    """Cron thread: swap in a verified download, else every poll_seconds start one background poll."""
    global _fetching, _pending, _since_poll, _reload_wanted
    with _lock:
        inst, _pending = _pending, None
        reload_only, _reload_wanted = _reload_wanted, False
    if inst is None and reload_only:
        # the trainer wrote the installed bytes into this folder itself, after Talon loaded the old ones
        _reload_or_restore(_updater())
        return
    if inst is not None:
        updater = _updater()
        try:
            updater.swap_in(inst)
        except upd.UpdateError as exc:
            _tell(f"Parrot model {inst.id} not installed", str(exc))
            return
        if _reload_or_restore(updater):
            logging.info(f"[parrot] now using model {inst.id}")
        return
    _since_poll += TICK_SECONDS
    if _since_poll < max(TICK_SECONDS, settings.get("user.parrot_model_poll_seconds")):
        return
    updater = _updater()
    with _lock:
        if updater is None or _fetching:
            return
        _fetching = True
    _since_poll = 0
    _worker.submit(_poll, updater)


def _model_name(updater) -> str:
    """The id model.json recorded, only while model.pkl still holds those bytes; otherwise the file's own hash prefix."""
    try:
        entry = updater._entry(updater.model_path, updater.state())
    except OSError:
        return "(none)"
    return entry.get("id") or entry["sha256"][:12]


def _reload_or_restore(updater, create=None) -> bool:
    """Build the parrot system from the file on disk. A model that will not load is declined: the previous file is put back
    and loaded when there is one, otherwise parrot stays off. One notification either way; polling goes on.
    """
    global _loaded_sha
    create = create or reload_system
    title = f"Parrot model {_model_name(updater)} not used"
    try:
        create()
        note_loaded()
        return True
    except Exception as exc:
        logging.exception("[parrot] the model failed to load")
        _loaded_sha = None  # no system runs on any bytes now
        try:
            updater.back()  # also declines the model that failed
        except upd.UpdateError:
            updater.decline_current()
            _tell(
                title,
                f"it failed to load ({exc}); parrot stays off until the trainer installs another model",
            )
            return False
        try:
            create()
            note_loaded()
            _tell(title, f"it failed to load ({exc}); back on the previous model")
            return True
        except Exception:
            logging.exception("[parrot] the previous model failed to load too")
            _tell(
                title,
                f"it failed to load ({exc}) and the previous model would not load either, so parrot stays off",
            )
            return False


def note_loaded():
    """Record which bytes the running system was built from, so adopted bytes that differ trigger a reload."""
    global _loaded_sha
    try:
        _loaded_sha = upd.file_sha256(PARROT_HOME / upd.MODEL)
    except OSError:
        _loaded_sha = None


def start_system(create) -> bool:
    """Start the parrot system at load; see _reload_or_restore for a model that will not load."""
    return _reload_or_restore(_any_updater(), create)


def reload_system():
    from . import parrot_integration

    parrot_integration.reload_system()


def ensure_model_at_start() -> bool:
    """Blocking, once at load: with no model.pkl there is nothing to start, so fetch the installed one first."""
    updater = _any_updater()
    if updater.model_path.is_file():
        return True
    if (
        _updater() is None
    ):  # following is off and there is no file: nothing to fetch from
        return False
    try:
        inst = updater.installed()
        try:
            if updater.fetch_candidate(inst) is not None:
                updater.swap_in(inst)
        except upd.UpdateError as exc:
            _tell(f"Parrot model {inst.id} not installed", str(exc))
    except upd.Unreachable as exc:
        _tell(
            "Parrot has no model",
            f"model.pkl is missing and the trainer gave nothing: {exc}",
        )
    except Exception:
        logging.exception("[parrot] could not fetch the first model")
    return updater.model_path.is_file()


def start():
    """Poll from now on, starting at once."""
    global _since_poll
    previous = getattr(builtins, _JOB_KEY, None)
    if previous is not None:
        cron.cancel(previous)
    # Talon has no unload hook, so the previous load's thread would wait for a call forever. It is stopped after its
    # timer is cancelled, so no old tick submits to it again.
    previous_worker = getattr(builtins, _WORKER_KEY, None)
    if previous_worker is not None and previous_worker is not _worker:
        previous_worker.stop()
    setattr(builtins, _WORKER_KEY, _worker)
    _since_poll = float("inf")
    setattr(builtins, _JOB_KEY, cron.interval(f"{TICK_SECONDS}s", _tick))


def _any_updater():
    return _updater() or upd.Updater(PARROT_HOME, "http://unused")


@mod.action_class
class Actions:
    def parrot_model_say():
        """Say which parrot model is loaded and since when"""
        text = upd.describe(_any_updater().state())
        print(text)
        app.notify("Parrot model", text)

    def parrot_model_follow(model_id: str, sha256: str) -> str:
        """Ask the trainer now instead of at the next poll, and say what this Mac will do with the model it installed"""
        global _since_poll
        updater = _updater()
        if updater is None:
            return "Talon follows no trainer here, so it keeps its model"
        inst = upd.Installed(model_id, sha256)
        if updater.declined(inst):
            return "you went back from that model, so Talon keeps the current one"
        if (model_id, _patterns_stamp()) in _refused:
            return "it did not fit this Mac's patterns before, so Talon keeps the current one"
        if (
            updater.model_path.is_file()
            and upd.file_sha256(updater.model_path) == sha256
        ):
            return "Talon already has it"
        _since_poll = float("inf")
        return "Talon is fetching it now"

    def parrot_model_back():
        """Restore the previous parrot model and stop following the installed one until the trainer installs another"""
        updater = _any_updater()
        try:
            updater.back()
        except upd.UpdateError as exc:
            app.notify("Parrot model", str(exc))
            return
        if _reload_or_restore(updater):
            app.notify("Parrot model", upd.describe(updater.state()))
