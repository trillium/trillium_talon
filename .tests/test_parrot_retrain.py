"""The mode bar says when a parrot sound is due, and voice shows why and installs the passing model.

Intent (the approved plan "Mode bar and a spoken status show which sound is due"): the cell is empty when nothing is
due or the trainer is unset or unreachable, reads "kitty due" when a sound is due and "model ready" when a passing
comparison waits; "parrot status" shows each sound's labeled clips out of 20, 7-day attempts, strong near-miss share,
retries and why it is due; "parrot model install" posts to the trainer with its token and the model updater takes the
new model; nothing blocks Talon.

The files in fixtures/parrot_retrain are replies of parrot-trainer's own server (commit e0c5daa) over a scratch home.
"""

import json
import shutil
import subprocess
import threading
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures/parrot_retrain"
NAMES = {
    "kitty_cmere_tongue_click": "kitty",
    "alviolar_tongue_click": "click",
    "lip_pop": "pop",
}


def reply(name):
    return json.loads((FIXTURES / f"{name}.json").read_text())


class Trainer:
    """Replays recorded replies on the trainer's two routes, and remembers what was asked."""

    def __init__(self):
        self.status = (200, reply("status"))
        self.install = (200, reply("install-200"))
        self.asked = []  # (method, path, Authorization header)
        self.hold = threading.Event()
        self.hold.set()
        trainer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _answer(self):
                auth = self.headers.get("Authorization")
                trainer.asked.append((self.command, self.path, auth))
                trainer.hold.wait(20)
                route = (self.command, self.path)
                code, body = {
                    ("GET", "/retrain/status"): trainer.status,
                    ("POST", "/models/install"): trainer.install,
                }.get(route, (404, {"error": "not found"}))
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = _answer

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"


@pytest.fixture
def trainer():
    t = Trainer()
    yield t
    t.hold.set()
    t.server.shutdown()
    t.server.server_close()


@pytest.fixture
def retrain(load_plugin):
    return load_plugin("trillium.plugin.parrot.parrot_retrain")


def finish(request):
    """Wait for the child itself, then let the tick read it."""
    if request.busy:
        request._current[0].wait(20)
    request.tick()


# -- words


@pytest.mark.parametrize(
    "name, words",
    [
        ("status", "kitty due"),
        ("status-two-due", "click due +1"),
        ("status-quiet", ""),
        ("status-ready", "model ready"),
    ],
)
def test_the_cell_names_the_due_sound_or_the_waiting_model(retrain, name, words):
    status = retrain.signal({"code": 200, "body": reply(name)})
    assert retrain.cell_text(status, NAMES) == words


@pytest.mark.parametrize(
    "answer",
    [
        {"code": 0, "body": {}},  # unreachable
        {"code": 404, "body": {"error": "not found"}},  # a trainer without the route
        {"code": 200, "body": {}},
    ],
)
def test_the_cell_is_empty_without_a_usable_reply(retrain, answer):
    assert retrain.cell_text(retrain.signal(answer), NAMES) == ""


def test_parrot_status_has_one_line_per_sound_with_its_counts_and_reason(retrain):
    status = retrain.signal({"code": 200, "body": reply("status")})
    assert retrain.table(status, NAMES) == [
        ("click", "0/20", "20", "5%", "0", ""),
        (
            "kitty",
            "0/20",
            "30",
            "13%",
            "0",
            "4 strong near-misses in 30 attempts (13%)",
        ),
        ("pop", "5/20", "12", "0%", "0", ""),
    ]


# -- the child process


def test_the_child_sends_the_token_from_its_file_and_keeps_it_off_its_command_line(
    retrain, trainer, tmp_path
):
    token = tmp_path / "token"
    token.write_text("lab-token-4417\n")
    commands, answers = [], []

    def popen(argv, **kw):
        commands.append(argv)
        return subprocess.Popen(argv, **kw)

    request = retrain.Request(popen=popen)
    request.start("status", trainer.url, str(token), 10, answers.append)
    finish(request)
    assert answers == [{"code": 200, "body": reply("status")}]
    assert trainer.asked == [("GET", "/retrain/status", "Bearer lab-token-4417")]
    assert "lab-token-4417" not in " ".join(commands[0])


def test_a_trainer_that_never_answers_is_not_waited_on_and_is_cut_off(retrain, trainer):
    trainer.hold.clear()
    now, answers = [100.0], []
    request = retrain.Request(clock=lambda: now[0])
    request.start("status", trainer.url, "", 60, answers.append)
    child = request._current[0]
    request.tick()  # returns with the child still waiting on the trainer
    assert (request.busy, answers, child.poll()) == (True, [], None)
    now[0] += 66
    request.tick()
    assert (request.busy, answers) == (False, [retrain.TIMED_OUT])
    assert child.wait(10) != 0


# -- Talon


@pytest.fixture
def talon(load_plugin, talon_settings, talon_actions, talon_cron, monkeypatch, trainer):
    mod = load_plugin("trillium.plugin.parrot.parrot_retrain_talon")
    said, cells, panels, followed = [], [], [], []
    talon_actions.register_test_action(
        "user", "notify", lambda text, *a: said.append(text)
    )
    talon_actions.register_test_action(
        "user", "mode_indicator_set_parrot_due", cells.append
    )
    talon_actions.register_test_action(
        "user",
        "parrot_model_follow",
        lambda i, s: followed.append((i, s)) or "Talon is fetching it now",
    )
    monkeypatch.setattr(mod.panel, "show", panels.append)
    talon_settings.set("user.parrot_clips_trainer_url", trainer.url)
    talon_settings.set("user.parrot_clips_trainer_token_file", "")
    mod.said, mod.cells, mod.panels, mod.followed = said, cells, panels, followed
    mod.act = mod.Actions
    yield mod
    mod._status_request.cancel()
    mod._install_request.cancel()


def poll(mod):
    mod._tick()
    finish(mod._status_request)


def test_a_mac_with_no_trainer_address_asks_nothing_and_shows_no_cell(
    talon, talon_settings, trainer
):
    talon_settings.set("user.parrot_clips_trainer_url", "")
    talon._tick()
    talon.act.parrot_status()
    talon.act.parrot_model_install()
    assert not talon._status_request.busy and not talon._install_request.busy
    assert trainer.asked == []
    assert talon.cells == [""]
    assert talon.said == [
        "parrot status: no parrot trainer is set on this computer",
        "no parrot trainer is set on this computer",
    ]


def test_the_poll_sets_the_cell_once_per_interval_and_clears_it_when_the_trainer_goes(
    talon, trainer, monkeypatch
):
    now = [1000.0]
    monkeypatch.setattr(talon.time, "monotonic", lambda: now[0])
    poll(talon)
    now[0] += 60
    poll(talon)
    assert len(trainer.asked) == 1
    assert talon.cells == ["kitty due"]
    trainer.status = (404, {"error": "not found"})
    now[0] += talon.POLL_S
    poll(talon)
    assert talon.cells == ["kitty due", ""]
    assert talon.panels == [] and talon.said == []


def test_parrot_status_shows_a_fresh_reading_or_says_the_trainer_did_not_answer(
    talon, trainer
):
    talon.act.parrot_status()
    finish(talon._status_request)
    assert [r[0] for r in talon.panels[0]["rows"]] == ["click", "kitty", "pop"]
    assert talon.panels[0]["model_ready"] is False
    trainer.server.shutdown()
    trainer.server.server_close()
    talon.act.parrot_status()
    finish(talon._status_request)
    assert len(talon.panels) == 1
    assert talon.said == ["parrot status: the trainer did not answer"]


def test_install_posts_once_hands_the_model_to_the_updater_and_rereads_the_status(
    talon, trainer
):
    trainer.status = (200, reply("status-ready"))
    poll(talon)
    talon.act.parrot_model_install()
    finish(talon._install_request)
    trainer.status = (200, reply("status"))
    poll(talon)
    done = reply("install-200")
    assert [a[:2] for a in trainer.asked] == [
        ("GET", "/retrain/status"),
        ("POST", "/models/install"),
        ("GET", "/retrain/status"),
    ]
    assert talon.followed == [(done["id"], done["sha256"])]
    assert talon.cells == ["model ready", "kitty due"]
    assert talon.said[-1] == (
        f"trainer installed model {done['id']}\nTalon is fetching it now"
    )


def test_a_refused_install_says_the_trainers_reason_and_hands_over_nothing(
    talon, trainer
):
    trainer.install = (409, reply("install-409"))
    talon.act.parrot_model_install()
    finish(talon._install_request)
    notice = talon.said[-1]
    assert notice.split() == f"not installed: {reply('install-409')['error']}".split()
    assert max(map(len, notice.splitlines())) <= 90  # one long line runs off screen
    assert talon.followed == []


def test_an_install_the_trainer_is_still_working_on_is_not_called_unanswered(
    talon, trainer, monkeypatch
):
    trainer.hold.clear()
    monkeypatch.setattr(talon, "INSTALL_TIMEOUT_S", 1)
    talon.act.parrot_model_install()
    finish(talon._install_request)  # the child's own timeout ends it
    assert [a[:2] for a in trainer.asked] == [("POST", "/models/install")]
    assert talon.said[-1] == (
        "no answer from the trainer yet; the install may still finish"
    )


def test_a_notice_draws_each_of_its_lines_on_its_own(load_plugin, monkeypatch):
    notify = load_plugin("trillium.notify.notify")
    words = reply("install-409")["error"][:80]
    monkeypatch.setitem(
        notify.notifications, 1, {"message": f"not installed:\n{words}"}
    )
    drawn = []
    notify.guis[1](types.SimpleNamespace(text=drawn.append))
    assert drawn == ["not installed:", words]


# -- the updater


def test_the_updater_is_asked_at_once_unless_the_model_is_loaded_or_was_backed_out(
    load_plugin, talon_settings, tmp_path, monkeypatch
):
    mod = load_plugin("trillium.plugin.parrot.parrot_model_talon")
    real = REPO / "trillium/plugin/parrot/model_backup_2026-01-04.pkl"
    shutil.copy(real, tmp_path / "model.pkl")
    monkeypatch.setattr(mod, "PARROT_HOME", tmp_path)
    talon_settings.set("user.parrot_model_trainer_url", "http://mini0:8750")
    loaded = mod.upd.file_sha256(tmp_path / "model.pkl")
    installed = reply("install-200")
    follow = mod.Actions.parrot_model_follow

    mod._since_poll = 0
    assert follow(loaded[:12], loaded) == "Talon already has it"
    assert mod._since_poll == 0
    assert follow(installed["id"], installed["sha256"]) == "Talon is fetching it now"
    assert mod._since_poll == float("inf")

    mod._since_poll = 0
    (tmp_path / "model.json").write_text(
        json.dumps({"declined": installed["id"]})  # what `parrot model back` records
    )
    assert follow(installed["id"], installed["sha256"]).startswith("you went back")
    assert mod._since_poll == 0


# -- the bar


def test_the_cell_sits_just_right_of_the_bar(load_plugin, mock_canvas):
    bar = load_plugin("trillium.plugin.mode_indicator.mode_indicator")
    bar._draw_parrot_cell(mock_canvas, "kitty due", 0, 35, bar_right=1066)
    (pill,) = [d[1] for d in mock_canvas.drawings if d[0] == "rrect"]
    assert [d[3] for d in mock_canvas.drawings if d[0] == "text"] == ["kitty due"]
    assert pill.rect.x == 1070
