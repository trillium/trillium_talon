"""The post-merge live sync never loses a live checkout's local work and names what a restart broke.

Intent (the repository owner's standing rule for this repo): after a merge, each Mac's live Talon checkout is brought
to the new main without discarding uncommitted work, Talon restarts, and its boot is checked. The git cases run real
repositories; the boot cases read trimmed real talon.log boots from before and after a broken main reached a Mac.
"""

import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "talon_live_sync"
spec = importlib.util.spec_from_file_location(
    "talon_live_sync_under_test", ROOT / ".scripts" / "talon_live_sync.py"
)
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)

KEYS_TALON = "<user.special_key>: key(special_key)\n"
KEYS_TALON_NEW = "<user.special_key>: user.press_special_key(special_key)\n"
KEYS_PY = '''from talon import Module, actions

mod = Module()


@mod.action_class
class Actions:
    def get_punctuation_words():
        """Gets the user.punctuation list"""
        return {}
'''
KEYS_PY_LOCAL = KEYS_PY + """
    def press_special_key(special_key: str):
        '''Press a special key and arm the next tongue-click for dictation'''
        actions.key(special_key)
        actions.user.set_next_repeat_action('user', 'dictation_mode', [])
"""
KEYS_PY_MAIN = KEYS_PY + '''
    def press_special_key(special_key: str):
        """Press a special key and arm the next tongue-click for dictation"""
        actions.key(special_key)
        actions.user.set_next_repeat_action("user", "dictation_mode", [])
'''
CSV = (
    b"Command trigger,Description\r\n"
    b"<user.raw_prose>,Raw dictation from engine\r\n"
    b"{user.prose_formatter} <user.prose>,Formatted prose commands\r\n"
)
CSV_ROW = b"<user.special_key>,Special key must not become the repeat/reverse target so click arms dictation\r\n"
CSV_MAIN = (
    CSV
    + CSV_ROW
    + b"prompt grant,Sudo grantor consent must never be the repeat target\r\n"
)
CSV_PATH = "trillium/plugin/repeater/excluded_commands.csv"


def run(cwd, *args):
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def write(repo, path, data):
    target = Path(repo) / path
    target.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        data = data.encode()
    target.write_bytes(data)


def commit(repo, message, files):
    for path, data in files.items():
        write(repo, path, data)
    run(repo, "add", "-A")
    run(repo, "commit", "-q", "-m", message)


@pytest.fixture
def world(tmp_path, monkeypatch):
    for var in ("GIT_AUTHOR", "GIT_COMMITTER"):
        monkeypatch.setenv(f"{var}_NAME", "Live Sync Test")
        monkeypatch.setenv(f"{var}_EMAIL", "live-sync@example.invalid")
    origin, upstream, live = (
        tmp_path / "origin.git",
        tmp_path / "upstream",
        tmp_path / "live",
    )
    run(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    run(tmp_path, "clone", "-q", str(origin), str(upstream))
    run(upstream, "checkout", "-q", "-b", "main")
    commit(
        upstream,
        "base",
        {
            "core/keys/keys.talon": KEYS_TALON,
            "core/keys/keys.py": KEYS_PY,
            CSV_PATH: CSV,
        },
    )
    run(upstream, "push", "-q", "origin", "main")
    run(tmp_path, "clone", "-q", str(origin), str(live))
    home = tmp_path / "talon-home"
    home.mkdir()
    monkeypatch.setattr(sync, "TALON_HOME", home)
    monkeypatch.setattr(sync, "talon_running", lambda: False)
    return {"origin": origin, "upstream": upstream, "live": live, "home": home}


def sync_live(world, capsys, *extra):
    code = sync.main(["--repo", str(world["live"]), *extra])
    return code, json.loads(capsys.readouterr().out)


def show(world, branch, path):
    """A file's bytes on an origin branch."""
    return subprocess.run(
        ["git", "show", f"{branch.removeprefix('refs/heads/')}:{path}"],
        cwd=world["origin"],
        check=True,
        capture_output=True,
    ).stdout


def rescue_branches(world):
    refs = run(
        world["origin"], "for-each-ref", "--format=%(refname)", "refs/heads/rescue"
    )
    return refs.split()


def land_on_main(world, message, files):
    commit(world["upstream"], message, files)
    run(world["upstream"], "push", "-q", "origin", "main")


def test_work_main_already_carries_is_saved_then_the_checkout_moves_to_main(
    world, capsys
):
    """The case seen live: an unpushed commit and an uncommitted edit, both since landed on main reformatted."""
    live = world["live"]
    commit(
        live,
        "special keys arm click-to-dictate",
        {"core/keys/keys.talon": KEYS_TALON_NEW, "core/keys/keys.py": KEYS_PY_LOCAL},
    )
    write(live, CSV_PATH, CSV + CSV_ROW)
    write(live, ".beads.gate.lock", b"")
    land_on_main(
        world,
        "land the special-key change",
        {
            "core/keys/keys.talon": KEYS_TALON_NEW,
            "core/keys/keys.py": KEYS_PY_MAIN,
            CSV_PATH: CSV_MAIN,
        },
    )

    code, summary = sync_live(world, capsys)

    assert code == 0, summary
    assert run(live, "rev-parse", "HEAD") == run(world["origin"], "rev-parse", "main")
    assert (
        run(live, "status", "--porcelain", "--untracked-files=all")
        == "?? .beads.gate.lock"
    )
    assert (live / CSV_PATH).read_bytes() == CSV_MAIN
    [rescue] = rescue_branches(world)
    assert show(world, rescue, "core/keys/keys.py") == KEYS_PY_LOCAL.encode()
    assert show(world, rescue, CSV_PATH) == CSV + CSV_ROW
    assert show(world, rescue, ".beads.gate.lock") == b""


def test_work_main_lacks_is_saved_and_the_checkout_is_left_as_it_was(world, capsys):
    live = world["live"]
    head = run(live, "rev-parse", "HEAD")
    edited = KEYS_PY + "\n\ndef only_here():\n    return 1\n"
    write(live, "core/keys/keys.py", edited)
    land_on_main(world, "main moves on", {CSV_PATH: CSV_MAIN})

    code, summary = sync_live(world, capsys)

    assert code == 1
    assert summary["plan"]["blocked"] == ["core/keys/keys.py"]
    assert run(live, "rev-parse", "HEAD") == head
    assert (live / "core/keys/keys.py").read_text() == edited
    [rescue] = rescue_branches(world)
    assert show(world, rescue, "core/keys/keys.py") == edited.encode()


def test_a_path_checked_by_hand_can_be_accepted(world, capsys):
    live = world["live"]
    write(live, "core/keys/keys.py", KEYS_PY + "\n\ndef only_here():\n    return 1\n")
    land_on_main(world, "main moves on", {CSV_PATH: CSV_MAIN})

    code, summary = sync_live(world, capsys, "--accept", "core/keys/keys.py")

    assert code == 0, summary
    assert (live / "core/keys/keys.py").read_text() == KEYS_PY
    assert len(rescue_branches(world)) == 1


def test_a_checkout_whose_only_change_is_an_untracked_file_main_lacks_moves_with_no_rescue(
    world, capsys
):
    write(world["live"], ".beads.gate.lock", b"")
    land_on_main(world, "main moves on", {CSV_PATH: CSV_MAIN})

    code, summary = sync_live(world, capsys)

    assert code == 0, summary
    assert run(world["live"], "rev-parse", "HEAD") == run(
        world["origin"], "rev-parse", "main"
    )
    assert (world["live"] / ".beads.gate.lock").exists()
    assert rescue_branches(world) == []


def test_a_file_main_stops_tracking_and_ignores_stays_on_disk(world, capsys):
    """Intent: main stopped tracking the parrot model and its old backups with the files kept on disk (the repository
    owner's ask), and the live sync never loses a live checkout's files. A file main deletes outright still goes.
    """
    model = "trillium/plugin/parrot/model.pkl"
    backup = "trillium/plugin/parrot/october-3.pkl"
    gone = "trillium/plugin/parrot/parrot_old.py"
    model_bytes, backup_bytes = b"\x80\x04\x95january", b"\x80\x04\x95october"
    land_on_main(
        world,
        "track the model",
        {model: model_bytes, backup: backup_bytes, gone: "OLD = 1\n"},
    )
    run(world["live"], "pull", "-q", "origin", "main")
    upstream = world["upstream"]
    run(upstream, "rm", "-q", "--cached", model, backup)
    run(upstream, "rm", "-q", gone)
    land_on_main(
        world, "stop tracking the model", {".gitignore": f"{model}\n{backup}\n"}
    )

    code, summary = sync_live(world, capsys)

    live = world["live"]
    assert code == 0, summary
    assert run(live, "rev-parse", "HEAD") == run(world["origin"], "rev-parse", "main")
    assert (live / model).read_bytes() == model_bytes
    assert (live / backup).read_bytes() == backup_bytes
    assert not (live / gone).exists()
    assert run(live, "status", "--porcelain", "--untracked-files=all") == ""
    assert run(live, "ls-files", "trillium/plugin/parrot") == ""
    assert rescue_branches(world) == []


BEFORE = FIXTURES / "talon_2026-12-11_boot_before_update.log"
ON_MAIN = FIXTURES / "talon_2026-12-13_boot_on_main.log"


@pytest.mark.parametrize("layout", ["same file", "rotated at midnight"])
def test_a_module_that_stopped_importing_is_named(tmp_path, layout):
    """Main once read a setting before Talon registered it: parrot_integration and the repeater stopped importing."""
    log = tmp_path / "talon.log"
    if layout == "same file":
        shutil.copy(BEFORE, log)
        offset = log.stat().st_size
        log.write_bytes(log.read_bytes() + ON_MAIN.read_bytes())
    else:
        shutil.copy(BEFORE, tmp_path / "talon.log.1")
        shutil.copy(ON_MAIN, log)
        offset = 0

    boot = sync.verify(log, offset, settle=0)

    assert (boot["errors"], boot["previous_boot_errors"]) == (7, 5)
    assert boot["new_import_failures"] == [
        "user.trillium_talon.trillium.plugin.parrot.parrot_integration",
        "user.trillium_talon.trillium.plugin.repeater.repeater",
    ]
    assert boot["draw_errors"] == []


def test_a_boot_logged_by_the_public_talon_release_is_read(tmp_path):
    """The public release logs no launch or startup-summary lines and drops the beta's 'init: ' and 'debug: '."""
    log = tmp_path / "talon.log"
    shutil.copy(FIXTURES / "talon_2026-12-13_boot_public_release.log", log)

    boot = sync.verify(log, 0, settle=0, quiet=0)

    assert boot["read"] and not boot["finished"]
    assert boot["new_import_failures"] == [
        "user.parrot_tester.parrot_tester",
        "user.parrot_tester.ui.page_patterns",
        "user.parrot_tester.ui.page_stats",
        "user.talon-gaze-ocr.gaze_ocr_talon",
        "user.trillium_talon.core.mouse_grid.mouse_grid",
        "user.trillium_talon.trillium.mouse_grid_centroid.centroid_mouse_grid",
        "user.trillium_talon.trillium.plugin.parrot.parrot_integration",
        "user.trillium_talon.trillium.plugin.parrot.parrot_reload",
        "user.trillium_talon.trillium.plugin.speak_history.speak_history",
    ]
