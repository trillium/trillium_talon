"""Talon follows the trainer's installed parrot model.

The trainer is a real HTTP server on localhost serving the contract parrot_model_update documents; the parrot folder is a tmp copy.
"""

import builtins
import hashlib
import importlib
import importlib.util
import json
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

_PATH = (
    Path(__file__).resolve().parent.parent
    / "trillium/plugin/parrot/parrot_model_update.py"
)
spec = importlib.util.spec_from_file_location("parrot_model_update_under_test", _PATH)
upd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(upd)

PATTERNS = {
    "lip-pop": {"sounds": ["lip_pop"], "threshold": {">power": 10}},
    "suppress_clicks": {
        "sounds": ["background_noise_talking"],
        "threshold": {">power": 15},
    },
}
OLD_LABELS = ["lip_pop", "background_noise_talking", "silence"]


def sha(b):
    return hashlib.sha256(b).hexdigest()


class Trainer:
    def __init__(self):
        self.installed = None  # (id, bytes, labels, sha override)
        self.token = None  # like parrot-trainer's `serve --token`: every request needs "Authorization: Bearer <token>"
        self.hits = []
        trainer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                trainer.hits.append(self.path)
                inst = trainer.installed
                if (
                    trainer.token
                    and self.headers.get("Authorization") != f"Bearer {trainer.token}"
                ):
                    self.send_response(401)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if self.path == "/models/installed" and inst:
                    body = json.dumps(
                        {
                            "id": inst["id"],
                            "sha256": inst.get("sha256") or sha(inst["bytes"]),
                            "labels": inst["labels"],
                        }
                    ).encode()
                elif inst and self.path == f"/models/{inst['id']}/model.pkl":
                    body = inst["bytes"]
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def install(self, id, data, labels, **kw):
        self.installed = {"id": id, "bytes": data, "labels": labels, **kw}


@pytest.fixture
def trainer():
    t = Trainer()
    yield t
    t.server.shutdown()


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "parrot"
    h.mkdir()
    (h / "patterns.json").write_text(json.dumps(PATTERNS))
    (h / "model.pkl").write_bytes(b"january-model")
    return h


def updater(home, trainer, roots=()):
    return upd.Updater(
        home, trainer.url, home / "patterns.json", roots, clock=lambda: 1000.0
    )


def follow(u):
    inst = u.installed()
    nxt = u.fetch_candidate(inst)
    if nxt is not None:
        u.swap_in(inst)
    return inst


def test_new_model_is_swapped_in_and_old_one_kept(home, trainer):
    trainer.install("aaaaaaaaaaaa", b"retrained", OLD_LABELS + ["kitty"])
    u = updater(home, trainer)
    follow(u)
    assert (home / "patterns.json").read_text() == json.dumps(PATTERNS)
    assert (home / "model.pkl").read_bytes() == b"retrained"
    assert (home / "model.previous.pkl").read_bytes() == b"january-model"
    assert u.loaded_id() == "aaaaaaaaaaaa"
    assert u.state()["since"] == 1000.0
    assert (
        not (home / "model.next.pkl").exists()
        and not (home / "model.next.pkl.part").exists()
    )


def test_same_id_downloads_nothing(home, trainer):
    trainer.install("aaaaaaaaaaaa", b"retrained", OLD_LABELS)
    u = updater(home, trainer)
    follow(u)
    trainer.hits.clear()
    follow(u)
    assert trainer.hits == ["/models/installed"]


def test_existing_model_with_the_installed_bytes_is_adopted_not_downloaded(
    home, trainer
):
    trainer.install("bbbbbbbbbbbb", b"january-model", OLD_LABELS)
    u = updater(home, trainer)
    follow(u)
    assert u.loaded_id() == "bbbbbbbbbbbb"
    assert trainer.hits == ["/models/installed"]
    assert not (home / "model.previous.pkl").exists()


def test_wrong_sha256_keeps_the_current_model(home, trainer):
    trainer.install(
        "aaaaaaaaaaaa", b"retrained", OLD_LABELS, sha256=sha(b"something else")
    )
    u = updater(home, trainer)
    with pytest.raises(upd.UpdateError, match="sha256"):
        follow(u)
    assert (home / "model.pkl").read_bytes() == b"january-model"
    assert (
        not (home / "model.next.pkl").exists()
        and not (home / "model.next.pkl.part").exists()
    )


def test_label_mismatch_is_refused_naming_the_pattern_and_the_talon_file(
    home, trainer, tmp_path
):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "parrot.talon").write_text(
        "-\nparrot(lip-pop):\n    user.noise_lip_pop()\n"
    )
    trainer.install(
        "aaaaaaaaaaaa", b"retrained", ["kitty", "background_noise_talking", "silence"]
    )
    before = (home / "patterns.json").read_bytes()
    u = updater(home, trainer, [root])
    with pytest.raises(upd.UpdateError) as e:
        follow(u)
    assert "'lip-pop' needs lip_pop (used by parrot.talon)" in str(e.value)
    assert "suppress_clicks" not in str(e.value)
    assert (home / "model.pkl").read_bytes() == b"january-model"
    assert not (home / "model.next.pkl").exists()
    assert (home / "patterns.json").read_bytes() == before


def test_unreachable_trainer_changes_nothing(home, trainer):
    trainer.server.shutdown()
    trainer.server.server_close()
    u = updater(home, trainer)
    with pytest.raises(upd.Unreachable):
        u.installed()
    assert sorted(p.name for p in home.iterdir()) == ["model.pkl", "patterns.json"]


def test_no_installed_model_yet_is_not_an_error(home, trainer):
    with pytest.raises(upd.Unreachable):
        updater(home, trainer).installed()


def test_missing_model_is_fetched_first_with_nothing_to_keep(home, trainer):
    (home / "model.pkl").unlink()
    trainer.install("aaaaaaaaaaaa", b"retrained", OLD_LABELS)
    follow(updater(home, trainer))
    assert (home / "model.pkl").read_bytes() == b"retrained"
    assert not (home / "model.previous.pkl").exists()
    assert "previous" not in updater(home, trainer).state()


def test_back_restores_previous_stays_off_the_declined_model_and_goes_forward_again(
    home, trainer
):
    trainer.install("aaaaaaaaaaaa", b"retrained", OLD_LABELS)
    u = updater(home, trainer)
    inst = follow(u)
    state = u.back()
    assert (home / "model.pkl").read_bytes() == b"january-model"
    assert u.declined(inst) and state["declined"] == "aaaaaaaaaaaa"
    u.back()
    assert (home / "model.pkl").read_bytes() == b"retrained"
    assert u.loaded_id() == "aaaaaaaaaaaa"


def test_back_without_a_previous_model_says_so_and_changes_nothing(home, trainer):
    u = updater(home, trainer)
    with pytest.raises(upd.UpdateError, match="no previous"):
        u.back()
    assert (home / "model.pkl").read_bytes() == b"january-model"


def test_a_different_installed_id_ends_the_decline(home, trainer):
    trainer.install("aaaaaaaaaaaa", b"retrained", OLD_LABELS)
    u = updater(home, trainer)
    follow(u)
    u.back()
    trainer.install("cccccccccccc", b"third", OLD_LABELS)
    assert not u.declined(u.installed())
    follow(u)
    assert (home / "model.pkl").read_bytes() == b"third"
    assert (home / "model.previous.pkl").read_bytes() == b"january-model"


def test_describe_names_the_model_and_when():
    assert upd.describe({"id": "aaaaaaaaaaaa", "since": 0}).startswith(
        "Parrot model aaaaaaaaaaaa, loaded since 19"
    )


# --- the Talon glue: poll, swap on the cron thread, one reload, one notification ---

_DIR = _PATH.parent


@pytest.fixture
def glue(monkeypatch, home, trainer, tmp_path):
    import talon

    pkg = types.ModuleType("pm_pkg")
    pkg.__path__ = [str(_DIR)]
    monkeypatch.setitem(sys.modules, "pm_pkg", pkg)
    for name in ("pm_pkg.parrot_model_update", "pm_pkg.parrot_model_talon"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    mod = importlib.import_module("pm_pkg.parrot_model_talon")
    monkeypatch.setattr(mod, "PARROT_HOME", home)
    monkeypatch.setattr(mod, "TALON_ROOTS", ())
    talon.settings.set("user.parrot_model_trainer_url", trainer.url)
    talon.settings.set("user.parrot_model_poll_seconds", 60)
    # never the real home's token file
    monkeypatch.setitem(
        talon.settings._values,
        "user.parrot_clips_trainer_token_file",
        str(tmp_path / "no-token-file"),
    )
    reloads, notes = [], []
    monkeypatch.setattr(mod, "reload_system", lambda: reloads.append(1))
    monkeypatch.setattr(
        talon.app,
        "notify",
        staticmethod(
            lambda title="", body="", sound=False: notes.append((title, body))
        ),
    )

    def run_poll():
        mod._since_poll = float("inf")
        mod._tick()
        polled = threading.Event()
        # one thread runs calls in order, so this one runs after the poll
        mod._worker.submit(polled.set)
        assert polled.wait(10)

    mod.run_poll, mod.reloads, mod.notes = run_poll, reloads, notes
    yield mod
    mod._worker.stop()
    talon.settings.set("user.parrot_model_trainer_url", "")


def test_glue_polls_share_one_thread(glue, trainer, monkeypatch):
    """Talon logs a stack-trace warning for every thread a user script starts. A new thread per poll put about 1,425 of
    them in one Mac's Talon log in one day."""
    # this Mac runs the trainer's installed model, so each poll only asks
    glue.note_loaded()
    trainer.install("aaaaaaaaaaaa", b"january-model", OLD_LABELS)
    # _tick runs on this thread, as it does on Talon's cron thread
    cron_thread = threading.current_thread()
    started = []
    real_start = threading.Thread.start

    def recording_start(thread):
        # the trainer's request threads are not the plugin's
        if threading.current_thread() is cron_thread:
            started.append(thread.name)
        real_start(thread)

    monkeypatch.setattr(threading.Thread, "start", recording_start)
    for _ in range(5):
        glue.run_poll()
    assert started == ["parrot-model-poll"]
    assert trainer.hits == ["/models/installed"] * 5
    assert glue.reloads == [] and glue.notes == []


def test_glue_a_reload_stops_the_previous_loads_poll_thread(glue, monkeypatch):
    """Talon has no module-unload hook, so a reloaded file's thread would otherwise wait for a poll forever."""
    import talon

    monkeypatch.setattr(builtins, glue._JOB_KEY, None, raising=False)
    monkeypatch.setattr(builtins, glue._WORKER_KEY, None, raising=False)
    glue.start()
    glue.run_poll()
    first_load_thread = glue._worker._thread
    monkeypatch.delitem(sys.modules, "pm_pkg.parrot_model_talon")
    reloaded = importlib.import_module("pm_pkg.parrot_model_talon")
    reloaded.start()
    talon.cron.cancel(getattr(builtins, reloaded._JOB_KEY))
    first_load_thread.join(5)
    assert not first_load_thread.is_alive()


def test_glue_swaps_once_and_reloads_once(glue, home, trainer):
    trainer.install("aaaaaaaaaaaa", b"retrained", OLD_LABELS)
    glue.run_poll()
    assert (
        home / "model.pkl"
    ).read_bytes() == b"january-model"  # the poll only downloads
    glue._tick()
    glue._tick()
    assert (home / "model.pkl").read_bytes() == b"retrained"
    assert glue.reloads == [1]


def test_glue_sends_the_token_file_to_a_trainer_that_requires_one(
    glue, home, trainer, tmp_path
):
    """A trainer started with a token answered the updater 401, so the model it installed never swapped in."""
    import talon

    token_file = tmp_path / "token"
    token_file.write_text("4f9c2b7e1a0d8e6c3b5a9f7d2e1c0b8a\n")
    talon.settings.set("user.parrot_clips_trainer_token_file", str(token_file))
    trainer.token = "4f9c2b7e1a0d8e6c3b5a9f7d2e1c0b8a"
    trainer.install("aaaaaaaaaaaa", b"retrained", OLD_LABELS)
    glue.run_poll()
    glue._tick()
    assert (home / "model.pkl").read_bytes() == b"retrained"
    assert glue.reloads == [1]


def test_glue_refused_model_notifies_once_and_is_not_downloaded_again(
    glue, home, trainer
):
    trainer.install("aaaaaaaaaaaa", b"retrained", ["kitty"])
    glue.run_poll()
    glue.run_poll()
    assert (
        len(glue.notes) == 1
        and "aaaaaaaaaaaa" in glue.notes[0][0]
        and "lip-pop" in glue.notes[0][1]
    )
    assert not [h for h in trainer.hits if h.endswith("model.pkl")]
    assert glue.reloads == [] and (home / "model.pkl").read_bytes() == b"january-model"


def test_glue_unreachable_trainer_is_silent(glue, home, trainer):
    trainer.server.shutdown()
    trainer.server.server_close()
    glue.run_poll()
    glue._tick()
    assert glue.notes == [] and glue.reloads == []


def test_glue_empty_url_turns_following_off(glue, monkeypatch):
    import talon

    talon.settings.set("user.parrot_model_trainer_url", "")
    polls = []
    monkeypatch.setattr(glue, "_poll", lambda updater: polls.append(updater))
    glue.run_poll()
    assert polls == []


def test_back_after_a_direct_write_does_not_trust_model_json(home, trainer):
    """model.json recorded the retrained bytes; the file is then overwritten directly. `back` must go by the bytes."""
    trainer.install("aaaaaaaaaaaa", b"retrained", OLD_LABELS)
    u = updater(home, trainer)
    follow(u)
    (home / "model.pkl").write_bytes(b"written-by-hand")
    state = u.back()
    assert (home / "model.pkl").read_bytes() == b"january-model"
    assert state["sha256"] == sha(b"january-model")
    assert state["previous"] == {
        "sha256": sha(b"written-by-hand")
    }  # no id: model.json knew other bytes
    assert state["declined_sha256"] == sha(b"written-by-hand")
    u.back()
    assert (home / "model.pkl").read_bytes() == b"written-by-hand"


def test_glue_starts_with_the_model_on_disk_when_following_is_off(glue, home):
    import talon

    talon.settings.set("user.parrot_model_trainer_url", "")
    assert glue.ensure_model_at_start() is True


class SettingsStillLoading:
    """Real Talon raises KeyError for a setting until the file that declares it has finished loading."""

    def get(self, name, default=None):
        raise KeyError(name)


def test_glue_starts_the_model_on_disk_before_talon_registers_its_settings(
    glue, home, monkeypatch
):
    """parrot_integration calls these while parrot_model_talon is still loading. A KeyError here failed the import of
    parrot_integration, and of the repeater that imports it, on every Talon start."""
    monkeypatch.setattr(glue, "settings", SettingsStillLoading())
    created = []
    assert glue.ensure_model_at_start() is True
    assert glue.start_system(lambda: created.append(1)) is True
    assert created == [1]


def test_glue_no_model_and_following_off_has_nothing_to_start(glue, home):
    import talon

    talon.settings.set("user.parrot_model_trainer_url", "")
    (home / "model.pkl").unlink()
    assert glue.ensure_model_at_start() is False


def test_glue_model_that_will_not_load_is_rolled_back_with_one_notification(
    glue, home, trainer, monkeypatch
):
    trainer.install("aaaaaaaaaaaa", b"retrained", OLD_LABELS)
    loaded = []

    def reload():
        loaded.append((home / "model.pkl").read_bytes())
        if loaded[-1] == b"retrained":
            raise RuntimeError("bad pickle")

    monkeypatch.setattr(glue, "reload_system", reload)
    glue.run_poll()
    glue._tick()
    assert loaded == [b"retrained", b"january-model"]
    assert (home / "model.pkl").read_bytes() == b"january-model"
    assert (
        len(glue.notes) == 1
        and "aaaaaaaaaaaa" in glue.notes[0][0]
        and "bad pickle" in glue.notes[0][1]
    )
    glue.run_poll()  # the failed model is declined: not fetched again
    assert len(glue.notes) == 1 and len(loaded) == 2


def test_same_id_but_rewritten_file_is_not_adopted(home, trainer):
    """A checkout or stash can rewrite the tracked model.pkl while model.json still names the installed id."""
    trainer.install("aaaaaaaaaaaa", b"retrained", OLD_LABELS)
    u = updater(home, trainer)
    follow(u)
    (home / "model.pkl").write_bytes(b"checked-out-old-bytes")
    follow(u)
    assert (home / "model.pkl").read_bytes() == b"retrained"
    assert (home / "model.previous.pkl").read_bytes() == b"checked-out-old-bytes"


def test_glue_bytes_written_straight_into_the_folder_are_adopted_and_reloaded(
    glue, home, trainer
):
    glue.note_loaded()  # the running system was built from the January bytes
    (home / "model.pkl").write_bytes(b"trainer-wrote-this")
    trainer.install("dddddddddddd", b"trainer-wrote-this", OLD_LABELS)
    glue.run_poll()
    assert trainer.hits == ["/models/installed"]
    glue._tick()
    glue._tick()
    assert glue.reloads == [1]
    assert updater(home, trainer).loaded_id() == "dddddddddddd"
    glue.run_poll()
    glue._tick()
    assert glue.reloads == [1]  # now loaded: nothing more to reload


def test_glue_start_with_a_fetched_model_that_will_not_load_rolls_back(
    glue, home, trainer
):
    trainer.install("aaaaaaaaaaaa", b"retrained", OLD_LABELS)
    assert glue.ensure_model_at_start() is True  # model.pkl exists, nothing fetched yet
    glue.run_poll()
    glue._tick()  # swaps in "retrained" and reloads (stand-in reload)
    glue.reloads.clear()
    builds = []

    def create():
        builds.append((home / "model.pkl").read_bytes())
        if builds[-1] == b"retrained":
            raise RuntimeError("bad pickle")

    assert glue.start_system(create) is True
    assert builds == [b"retrained", b"january-model"]
    assert len(glue.notes) == 1 and "bad pickle" in glue.notes[0][1]
    trainer.hits.clear()
    glue.run_poll()
    assert len(glue.notes) == 1 and trainer.hits == ["/models/installed"]


def test_glue_start_with_no_previous_model_starts_without_one_and_declines_it(
    glue, home, trainer
):
    (home / "model.pkl").write_bytes(b"retrained")
    trainer.install("aaaaaaaaaaaa", b"retrained", OLD_LABELS)

    def create():
        raise RuntimeError("bad pickle")

    assert glue.start_system(create) is False
    assert (home / "model.pkl").read_bytes() == b"retrained"
    assert updater(home, trainer).declined(updater(home, trainer).installed())
    assert len(glue.notes) == 1 and "bad pickle" in glue.notes[0][1]
    glue.run_poll()
    glue._tick()
    assert glue.reloads == [] and len(glue.notes) == 1


def test_glue_trainer_written_bytes_that_will_not_load_are_declined_once_with_no_previous_file(
    glue, home, trainer, monkeypatch
):
    """Bytes copied into the folder by hand or by an older trainer leave this Mac with no model.previous.pkl."""
    glue.note_loaded()
    attempts = []

    def reload():
        attempts.append((home / "model.pkl").read_bytes())
        raise RuntimeError("bad pickle")

    monkeypatch.setattr(glue, "reload_system", reload)
    (home / "model.pkl").write_bytes(b"trainer-wrote-this")
    trainer.install("dddddddddddd", b"trainer-wrote-this", OLD_LABELS)
    for _ in range(3):
        glue.run_poll()
        glue._tick()
    assert attempts == [b"trainer-wrote-this"]
    assert len(glue.notes) == 1 and "bad pickle" in glue.notes[0][1]


def test_glue_a_fixed_model_is_picked_up_while_no_system_runs(
    glue, home, trainer, monkeypatch
):
    def broken():
        raise RuntimeError("bad pickle")

    (home / "model.pkl").write_bytes(b"trainer-wrote-this")
    assert glue.start_system(broken) is False  # nothing runs, model declined
    trainer.install("eeeeeeeeeeee", b"fixed-model", OLD_LABELS)
    (home / "model.pkl").write_bytes(
        b"fixed-model"
    )  # an older trainer's install overwrote it in place
    glue.run_poll()
    glue._tick()
    assert glue.reloads == [1]
    assert updater(home, trainer).loaded_id() == "eeeeeeeeeeee"


def test_glue_load_failure_names_the_bytes_that_failed_not_a_stale_model_json_id(
    glue, home, trainer
):
    trainer.install("aaaaaaaaaaaa", b"retrained", OLD_LABELS)
    follow(updater(home, trainer))  # model.json now names aaaaaaaaaaaa
    (home / "model.pkl").write_bytes(
        b"installed-while-talon-was-off"
    )  # the trainer's install wrote a new model

    def create():
        raise RuntimeError("bad pickle")

    glue.start_system(create)
    assert len(glue.notes) == 1
    assert (
        sha(b"installed-while-talon-was-off")[:12] in glue.notes[0][0]
        and "aaaaaaaaaaaa" not in glue.notes[0][0]
    )
