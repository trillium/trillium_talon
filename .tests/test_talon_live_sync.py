"""The post-merge live sync never loses a live checkout's local work and names what a restart broke.

Intent (the repository owner's standing rule for this repo): after a merge, each Mac's live Talon checkout is brought
to the new main without discarding uncommitted work, Talon restarts, and its boot is checked. The git cases run real
repositories; the boot cases read trimmed real talon.log boots from before and after a broken main reached a Mac, and
from a Mac running the public Talon release.
"""

import contextlib
import importlib.util
import json
import os
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import NamedTuple

import pytest

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "talon_live_sync"
spec = importlib.util.spec_from_file_location(
    "talon_live_sync_under_test", ROOT / ".scripts" / "talon_live_sync.py"
)
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)
# The world fixture stands in for it; the tests of which Talon counts as running put it back.
SYNC_TALON_RUNNING = sync.talon_running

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
KEYS_PY_LOCAL = (
    KEYS_PY
    + """
    def press_special_key(special_key: str):
        '''Press a special key and arm the next tongue-click for dictation'''
        actions.key(special_key)
        actions.user.set_next_repeat_action('user', 'dictation_mode', [])
"""
)
KEYS_PY_MAIN = (
    KEYS_PY
    + '''
    def press_special_key(special_key: str):
        """Press a special key and arm the next tongue-click for dictation"""
        actions.key(special_key)
        actions.user.set_next_repeat_action("user", "dictation_mode", [])
'''
)
CSV = (
    b"Command trigger,Description\r\n"
    + b"<user.raw_prose>,Raw dictation from engine\r\n"
    + b"{user.prose_formatter} <user.prose>,Formatted prose commands\r\n"
)
CSV_ROW = b"<user.special_key>,Special key must not become the repeat/reverse target so click arms dictation\r\n"
CSV_MAIN = (
    CSV
    + CSV_ROW
    + b"prompt grant,Sudo grantor consent must never be the repeat target\r\n"
)
CSV_PATH = "trillium/plugin/repeater/excluded_commands.csv"
# Lines of this repository's .gitignore. Main tracks files that the first two cover, added with `git add -f`.
IGNORES = ".beads/\ncore/system_paths-*\ntrillium/plugin/prose_overlay\n"
PATHS_LIST = "core/system_paths-studio.talon-list"
PATHS_LOCAL = "list: user.system_paths\nhostname: studio\n-\n\ndesk: /Users/me/Desktop\nwork: /Volumes/Work\n"
PATHS_MAIN = "list: user.system_paths\nhostname: studio\n-\n\ndesk: /Users/me/Desktop\n"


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
    run(repo, "add", "-f", "--", *files)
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
            ".gitignore": IGNORES,
        },
    )
    run(upstream, "push", "-q", "origin", "main")
    run(tmp_path, "clone", "-q", str(origin), str(live))
    home = tmp_path / "talon-home"
    home.mkdir()
    monkeypatch.setattr(sync, "TALON_HOME", home)
    monkeypatch.setattr(sync, "talon_running", lambda: False)
    # The macOS path unless a test says otherwise, whatever system runs the tests.
    monkeypatch.setattr(sync, "LINUX", False)
    # Keeps the sync away from the launchd of the Mac running the tests.
    monkeypatch.setattr(sync, "sync_start_on_login", lambda: "on")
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


def test_files_already_identical_to_mains_stay_untouched_through_the_move(
    world, capsys
):
    """Bug fixed: files tried live before they were merged, then landed on main unchanged, made git refuse the switch
    ("untracked working tree files would be overwritten by checkout") after another file had already taken main's
    version."""
    live = world["live"]
    tried_live = {
        "trillium/screen_record/screen_record.talon": "screen record start: user.screen_record_start()\n",
        "core/keys/keys.talon": KEYS_TALON_NEW,
    }
    for path, data in tried_live.items():
        write(live, path, data)
    write(live, "core/keys/keys.py", KEYS_PY_LOCAL)
    before = {path: (live / path).stat() for path in tried_live}
    land_on_main(
        world,
        "land what was tried live",
        {**tried_live, "core/keys/keys.py": KEYS_PY_MAIN},
    )

    code, summary = sync_live(world, capsys)

    assert code == 0, summary
    assert run(live, "rev-parse", "HEAD") == run(world["origin"], "rev-parse", "main")
    assert run(live, "status", "--porcelain", "--untracked-files=all") == ""
    for path, data in tried_live.items():
        now = (live / path).stat()
        assert (live / path).read_text() == data
        # Git replaces a file it writes, which Talon would hot-reload.
        assert (now.st_ino, now.st_mtime_ns) == (
            before[path].st_ino,
            before[path].st_mtime_ns,
        )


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


def test_an_edited_file_main_deleted_can_be_accepted(world, capsys):
    """Bug fixed: git rm refused a file edited here, so the sync stopped after taking main's other files."""
    live = world["live"]
    edited = KEYS_PY + "\n\ndef only_here():\n    return 1\n"
    write(live, "core/keys/keys.py", edited)
    run(world["upstream"], "rm", "-q", "core/keys/keys.py")
    land_on_main(world, "main drops keys.py", {CSV_PATH: CSV_MAIN})

    code, summary = sync_live(world, capsys, "--accept", "core/keys/keys.py")

    assert code == 0, summary
    assert run(live, "rev-parse", "HEAD") == run(world["origin"], "rev-parse", "main")
    assert not (live / "core/keys/keys.py").exists()
    assert run(live, "status", "--porcelain", "--untracked-files=all") == ""
    [rescue] = rescue_branches(world)
    assert show(world, rescue, "core/keys/keys.py") == edited.encode()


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


@pytest.mark.parametrize(
    ("local", "on_main"),
    [
        pytest.param(PATHS_LIST, PATHS_LIST, id="main has other contents at its path"),
        pytest.param(
            ".beads/backup", ".beads/backup/config.jsonl", id="main has a folder there"
        ),
        pytest.param(
            ".beads/backup/config.jsonl", ".beads/backup", id="main has a file there"
        ),
    ],
)
def test_an_ignored_file_the_move_would_lose_is_reported_and_kept_off_origin(
    world, capsys, local, on_main
):
    """Bug fixed: git overwrites or deletes an ignored file when it switches, so once main tracked something in its place the sync
    lost it and reported success. The ignore rules cover private files, so it must not reach the public origin."""
    live = world["live"]
    head = run(live, "rev-parse", "HEAD")
    write(live, local, PATHS_LOCAL)
    write(live, CSV_PATH, CSV + CSV_ROW)
    land_on_main(
        world, "track an ignored path", {on_main: PATHS_MAIN, CSV_PATH: CSV_MAIN}
    )

    code, summary = sync_live(world, capsys)

    assert code == 1
    assert summary["plan"]["blocked"] == [local]
    assert summary["plan"]["ignored_in_the_way"] == [local]
    assert run(live, "rev-parse", "HEAD") == head
    assert (live / local).read_text() == PATHS_LOCAL
    [rescue] = rescue_branches(world)
    assert show(world, rescue, CSV_PATH) == CSV + CSV_ROW
    assert local not in run(world["origin"], "ls-tree", "-r", "--name-only", rescue)


def test_an_ignored_link_where_main_has_a_folder_is_reported_and_kept(world, capsys):
    """The .gitignore entry for prose_overlay is for a link to a checkout outside this one."""
    link = world["live"] / "trillium" / "plugin" / "prose_overlay"
    link.symlink_to(world["home"])
    land_on_main(
        world, "adopt the overlay", {"trillium/plugin/prose_overlay/overlay.py": ""}
    )

    code, summary = sync_live(world, capsys)

    assert code == 1
    assert summary["plan"]["blocked"] == ["trillium/plugin/prose_overlay"]
    assert link.readlink() == world["home"]


@pytest.mark.parametrize(
    ("local", "accept"),
    [(PATHS_MAIN, ()), (PATHS_LOCAL, ("--accept", PATHS_LIST))],
    ids=["same contents as main", "accepted by hand"],
)
def test_an_ignored_file_identical_to_mains_or_accepted_does_not_stop_the_move(
    world, capsys, local, accept
):
    write(world["live"], PATHS_LIST, local)
    write(world["live"], ".beads/last-touched", "trillium_talon-4f2\n")
    land_on_main(world, "track this Mac's paths", {PATHS_LIST: PATHS_MAIN})

    code, summary = sync_live(world, capsys, *accept)

    assert code == 0, summary
    assert run(world["live"], "rev-parse", "HEAD") == run(
        world["origin"], "rev-parse", "main"
    )
    assert (world["live"] / PATHS_LIST).read_text() == PATHS_MAIN
    assert (world["live"] / ".beads/last-touched").exists()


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
        world,
        "stop tracking the model",
        {".gitignore": IGNORES + f"{model}\n{backup}\n"},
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


def test_on_linux_a_running_talon_is_left_alone_after_the_move(
    world, capsys, monkeypatch
):
    """Linux: restart_talon expects Talon in ~/talon, so the sync moves the checkout and leaves Talon be."""
    monkeypatch.setattr(sync, "LINUX", True)
    monkeypatch.setattr(sync, "talon_running", lambda: True)
    monkeypatch.setattr(
        sync, "restart", lambda start: pytest.fail("the sync restarted Talon on Linux")
    )
    land_on_main(world, "main moves on", {CSV_PATH: CSV_MAIN})

    code, summary = sync_live(world, capsys)

    assert code == 0, summary
    assert run(world["live"], "rev-parse", "HEAD") == run(
        world["origin"], "rev-parse", "main"
    )
    assert summary["result"].startswith("moved; Talon is running")
    assert "boot" not in summary


def test_on_linux_a_stopped_talon_stays_stopped(world, capsys, monkeypatch):
    monkeypatch.setattr(sync, "LINUX", True)
    monkeypatch.setattr(
        sync, "restart", lambda start: pytest.fail("the sync started Talon on Linux")
    )
    land_on_main(world, "main moves on", {CSV_PATH: CSV_MAIN})

    code, summary = sync_live(world, capsys)

    assert code == 0, summary
    assert summary["result"] == (
        "moved; Talon is not running here and starts on Linux only by hand"
    )


def test_on_linux_start_is_refused_before_anything_moves(world, capsys, monkeypatch):
    monkeypatch.setattr(sync, "LINUX", True)
    land_on_main(world, "main moves on", {CSV_PATH: CSV_MAIN})
    head = run(world["live"], "rev-parse", "HEAD")

    with pytest.raises(SystemExit) as stopped:
        sync.main(["--repo", str(world["live"]), "--start"])

    assert stopped.value.code == 2
    assert "cannot start Talon on Linux" in capsys.readouterr().err
    assert run(world["live"], "rev-parse", "HEAD") == head


@pytest.fixture
def short_home(monkeypatch):
    """A HOME whose ~/.talon/.sys/repl.sock fits the 104 bytes macOS allows a socket path, which tmp_path exceeds."""
    home = Path(tempfile.mkdtemp(prefix="sync-", dir="/tmp"))
    (home / ".talon" / ".sys").mkdir(parents=True)
    monkeypatch.setattr(sync, "TALON_HOME", home / ".talon")
    yield home
    shutil.rmtree(home)


def repl_socket(home):
    """A socket listening where Talon serves its REPL under `home`."""
    repl = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    repl.bind(str(home / ".talon" / ".sys" / "repl.sock"))
    repl.listen()
    return repl


@pytest.fixture
def talon_copy(tmp_path):
    """A process named Talon under a HOME of its own, as a test copy of Talon runs. Talon's beta and public release
    name the macOS process Talon."""
    other = tmp_path / "copy-home"
    (other / "bin").mkdir(parents=True)
    shutil.copy(shutil.which("sleep"), other / "bin" / "Talon")
    copy = subprocess.Popen(
        [str(other / "bin" / "Talon"), "300"], env={**os.environ, "HOME": str(other)}
    )
    yield copy
    copy.kill()
    copy.wait()


def test_a_stopped_talon_beside_a_test_copy_is_reported_not_running_after_the_move(
    world, capsys, monkeypatch, short_home, talon_copy
):
    """The bug: with this home's Talon stopped and a test copy of Talon running, the sync counted the copy by its
    process name, drove this home's REPL, which nothing answered, and failed after waiting 60 s for a launch."""
    monkeypatch.setattr(sync, "talon_running", SYNC_TALON_RUNNING)
    repl_socket(short_home).close()  # the socket file a stopped Talon leaves behind
    land_on_main(world, "main moves on", {CSV_PATH: CSV_MAIN})

    code, summary = sync_live(world, capsys)

    assert code == 0, summary
    assert summary["result"] == (
        "moved; Talon is not running here (use --start to read a boot)"
    )
    assert run(world["live"], "rev-parse", "HEAD") == run(
        world["origin"], "rev-parse", "main"
    )


@pytest.mark.parametrize("linux", [True, False])
def test_talon_counts_as_running_while_it_answers_this_homes_repl(
    monkeypatch, short_home, linux
):
    """On each system the sync counts this home's Talon as running while it answers the REPL socket, and not once the
    socket file it leaves behind refuses the connection."""
    monkeypatch.setattr(sync, "LINUX", linux)
    with repl_socket(short_home):
        assert sync.talon_running()
    assert not sync.talon_running()


# A stay-open applet stands in for Talon: it stays running until it is quit. Each launch logs its app folder, its
# process id, the HOME and PATH it was given and the names of its variables, never their values, which can be the
# tester's own tokens. Like Talon it writes launch_timestamp at launch, here only in the test's own home, so a launch on
# any other home writes nothing there.
APPLET = """
on run
	do shell script quoted form of "{hook}" & " " & quoted form of (POSIX path of (path to me)) & " $PPID"
end run

on idle
	return 30
end idle
"""
HOOK = """#!/bin/sh
names=$(env | sed -n 's/^\\([A-Za-z_][A-Za-z0-9_]*\\)=.*/\\1/p' | tr '\\n' ' ')
printf '%s\\t%s\\t%s\\t%s\\t%s\\n' "$1" "$2" "$HOME" "$PATH" "$names" >> '{log}'
if [ "$HOME" = '{home}' ]; then echo "$2" > "$HOME/.talon/launch_timestamp"; fi
"""


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class Launch(NamedTuple):
    app: Path
    pid: int
    home: str
    path: str
    names: set


def launches(log):
    """Each launch, oldest first."""
    if not log.exists():
        return []
    return [
        Launch(Path(app).resolve(), int(pid), home, path, set(names.split()))
        for app, pid, home, path, names in (
            line.split("\t") for line in log.read_text().splitlines()
        )
    ]


@pytest.fixture
def stand_in_app(tmp_path, short_home):
    """(app, log): the applet as the Talon.app of `short_home`, and the log of its launches. Quits them at the end."""
    if sys.platform != "darwin" or shutil.which("osacompile") is None:
        pytest.skip("needs macOS LaunchServices and osacompile")
    log, hook, source = (
        tmp_path / "launches.tsv",
        tmp_path / "launched.sh",
        tmp_path / "probe.applescript",
    )
    hook.write_text(HOOK.format(log=log, home=short_home))
    hook.chmod(0o755)
    source.write_text(APPLET.format(hook=hook))
    app = tmp_path / "Probe.app"
    subprocess.run(
        ["osacompile", "-s", "-o", str(app), str(source)],
        check=True,
        capture_output=True,
    )
    (short_home / ".talon" / "bin").mkdir()
    (short_home / ".talon" / "bin" / ".resources").write_text(
        f"{app}/Contents/Resources\n"
    )
    yield app, log
    for launch in launches(log):
        with contextlib.suppress(ProcessLookupError):
            os.kill(launch.pid, signal.SIGTERM)


def test_start_opens_this_homes_app_beside_a_test_copy_running_from_it(
    tmp_path, short_home, stand_in_app
):
    """The bug's --start case: with this home's Talon stopped, --start must start it even while a test copy runs, here
    one opened from the same app under another HOME, which LaunchServices would only bring to the front."""
    app, log = stand_in_app
    subprocess.run(
        ["open", "-n", "--env", f"HOME={tmp_path / 'copy-home'}", str(app)], check=True
    )
    deadline = time.monotonic() + 30
    while not launches(log) and time.monotonic() < deadline:
        time.sleep(0.2)
    [copy] = launches(log)

    assert sync.restart(start=True)

    [_, opened] = launches(log)
    assert (opened.app, opened.home) == (app.resolve(), str(short_home))
    assert opened.pid != copy.pid
    assert alive(copy.pid)


def start_through_the_sync(app, tmp_path):
    assert sync.restart(start=True)


def start_through_restart_talon(app, tmp_path):
    """Runs the restart_talon action's own script on the stand-in app. The stand-ins for osascript and pgrep keep it
    from quitting, or waiting for, a real Talon on the Mac that runs the tests."""
    from trillium.restart_talon import RESTART_SCRIPT_MACOS

    tools = tmp_path / "tools"
    tools.mkdir()
    for name, code in (("osascript", 0), ("pgrep", 1)):
        (tools / name).write_text(f"#!/bin/sh\nexit {code}\n")
        (tools / name).chmod(0o755)
    assert RESTART_SCRIPT_MACOS.count("/Applications/Talon.app") == 1
    script = RESTART_SCRIPT_MACOS.replace(
        "/Applications/Talon.app", shlex.quote(str(app))
    )
    env = {**os.environ, "PATH": f"{tools}:{os.environ['PATH']}"}
    subprocess.run(["/bin/bash", "-c", script], env=env, check=True, timeout=60)


@pytest.mark.parametrize("start", [start_through_the_sync, start_through_restart_talon])
def test_talon_starts_with_the_login_sessions_variables_and_none_of_the_callers(
    tmp_path, monkeypatch, short_home, stand_in_app, start
):
    """The bug: open hands an app its caller's variables, so a Talon opened from an agent session's shell ran with that
    session's sign-in token and paths, passed them to every program it started, and carried them through each
    restart."""
    app, log = stand_in_app
    monkeypatch.setenv("HOME", str(short_home))
    monkeypatch.setenv("SESSION_SIGN_IN_TOKEN", "planted")
    monkeypatch.setenv("PATH", f"{tmp_path}/session-tools:{os.environ['PATH']}")

    start(app, tmp_path)

    [talon] = launches(log)
    assert talon.home == str(short_home)
    assert "SESSION_SIGN_IN_TOKEN" not in talon.names
    assert f"{tmp_path}/session-tools" not in talon.path
    assert {"USER", "LOGNAME", "SHELL", "TMPDIR", "PATH"} <= talon.names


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


def test_a_public_release_boot_is_compared_with_the_boot_before(tmp_path):
    """Bug fixed: on a Mac running public Talon 0.4.0 the sync printed finished false and null error counts for these
    two boots, because it looked for the beta's 'init: ' before the launch and startup-summary lines."""
    log = tmp_path / "talon.log"
    shutil.copy(FIXTURES / "talon_2026-12-22_public_boots.log", log)
    offset = log.read_bytes().index(b"2026-12-22 18:14:00.527 DEBUG Talon Version")

    boot = sync.verify(log, offset, settle=0, quiet=0)

    assert boot["finished"]
    assert (boot["errors"], boot["warnings"], boot["previous_boot_errors"]) == (
        22,
        189,
        22,
    )
    assert boot["new_import_failures"] == []
    # The macro rules parse error comes before the launch line, so it is a startup error, not a runtime one.
    assert boot["runtime_errors"] == []


def test_an_error_after_a_public_release_boots_launch_is_a_runtime_error(tmp_path):
    """Bug fixed: on public Talon the sync never saw the launch line, so it classed no error as a runtime error. On
    this boot the mode indicator's draw callback failed 90 ms after launch."""
    log = tmp_path / "talon.log"
    shutil.copy(FIXTURES / "talon_2026-10-17_public_boot_draw_error.log", log)
    draw = '2026-10-17 01:36:07.562 ERROR cb error topic="draw" cb=on_draw'

    boot = sync.verify(log, 0, settle=0, quiet=0)

    assert boot["finished"] and boot["errors"] == 8
    assert boot["runtime_errors"] == [draw]
    assert boot["draw_errors"] == [draw]


def test_a_public_release_boot_that_never_launched_is_read_unfinished(tmp_path):
    """A user script's 'ready' callback (talon-axkit's notification monitor) stalled, so this boot never logged its
    launch line.

    Import failures are read in the public release's form, without the beta's 'debug: '.
    """
    log = tmp_path / "talon.log"
    shutil.copy(FIXTURES / "talon_2026-12-13_public_boot_stalled.log", log)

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


def test_a_boot_that_never_launched_needs_a_look_naming_the_stalled_callback(tmp_path):
    """Bug fixed: a sync on Dec 14 called this public Talon boot live. talon-axkit's notification monitor hung in its
    'ready' callback, so Talon never logged its launch line, and the same modules had failed on the boot before, so
    nothing looked new. The herdr tab name refreshes stalled 4 s on the cron thread and recovered."""
    log = tmp_path / "talon.log"
    shutil.copy(FIXTURES / "talon_2026-12-14_public_boot_hung_after_sync.log", log)
    offset = log.read_bytes().index(b"2026-12-14 14:41:14.612 DEBUG Talon Version")

    boot = sync.verify(log, offset, settle=0, quiet=0)

    assert (boot["new_import_failures"], boot["draw_errors"]) == ([], [])
    recall = "user.trillium_talon.plugin.recall.herdr_tab_voice"
    assert boot["stalled"] == [
        {
            "callback": "user.talon-axkit.notification:monitor()",
            "event": "ready",
            "thread": "loader",
            "seconds": 70.0,
        },
        {
            "callback": f"{recall}:refresh_names()",
            "event": "cron",
            "thread": "cron",
            "seconds": 4.0,
        },
        {
            "callback": f"{recall}:Cron.interval.<locals>.call()",
            "event": "cron",
            "thread": "cron",
            "seconds": 4.0,
        },
    ]
    assert sync.verdict(boot) == (
        "the boot needs a look: Talon logged no launch line; the 'ready' callback "
        + "user.talon-axkit.notification:monitor() stalled 70 s on the loader thread"
    )


def test_a_public_release_boot_that_launched_with_no_new_failures_is_live(tmp_path):
    """The boot's 22 startup errors are the same ones the boot before had, so the sync calls it live."""
    log = tmp_path / "talon.log"
    shutil.copy(FIXTURES / "talon_2026-12-22_public_boots.log", log)
    offset = log.read_bytes().index(b"2026-12-22 18:14:00.527 DEBUG Talon Version")

    boot = sync.verify(log, offset, settle=0, quiet=0)

    assert sync.verdict(boot) == "live"


AGENT_FILES = (
    ".scripts/install_poll_agent.sh",
    ".scripts/talon_poll_agent.py",
    "trillium/plugin/twitch/twitch_auth.py",
)


@pytest.fixture
def launchd(tmp_path, monkeypatch):
    """A Mac's home and launchd for the repository's own installer: a launchctl stand-in, and a sleep that returns at
    once. Holds the job's state in `job` and one line per start in `starts`."""
    state, tools = tmp_path / "launchd", tmp_path / "tools"
    state.mkdir()
    tools.mkdir()
    shutil.copy(FIXTURES / "launchctl", tools / "launchctl")
    (tools / "sleep").write_text("#!/bin/sh\n")
    (tools / "sleep").chmod(0o755)
    (tmp_path / "home" / "Library" / "LaunchAgents").mkdir(parents=True)
    monkeypatch.setattr(sync.sys, "platform", "darwin")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")
    monkeypatch.setenv("LAUNCHD", str(state))
    return state


@pytest.fixture
def agent_repo(tmp_path):
    repo = tmp_path / "repo"
    for path in AGENT_FILES:
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / path, repo / path)
    return repo


def starts(launchd):
    return len((launchd / "starts").read_text().splitlines())


def test_an_updated_poll_agent_replaces_the_loaded_copy_and_is_left_running(
    tmp_path, launchd, agent_repo
):
    """Intent: every Talon Mac runs main's talon-poll agent after a sync (docs/poll-agent.md). On a Mac with an older
    copy loaded, the update once stopped that copy and failed to start the new one."""
    assert sync.sync_poll_agent(agent_repo) == "installed"
    assert sync.sync_poll_agent(agent_repo) == "current"
    assert starts(launchd) == 1

    write(agent_repo, ".scripts/talon_poll_agent.py", "newer agent")
    assert sync.sync_poll_agent(agent_repo) == "installed"
    installed = tmp_path / "home" / ".local" / "share" / "talon-poll-agent"
    assert (installed / "talon_poll_agent.py").read_text() == "newer agent"
    assert (launchd / "job").read_text() == "running\n"
    assert starts(launchd) == 2


def test_a_poll_agent_that_is_not_running_is_named_and_started(launchd, agent_repo):
    """Intent: a sync does not call an agent current when its files match and it is stopped."""
    sync.sync_poll_agent(agent_repo)
    (launchd / "job").unlink()
    assert sync.sync_poll_agent(agent_repo) == "started: it was not running"
    assert (launchd / "job").read_text() == "running\n"


def test_a_poll_agent_that_cannot_run_fails_the_sync_after_the_move(
    world, launchd, capsys
):
    """Intent: the sync that left a Mac without its agent exited 0. It still moves the checkout, and says so."""
    (launchd / "program-fails").touch()
    for path in AGENT_FILES:
        write(world["upstream"], path, "")
        shutil.copymode(ROOT / path, world["upstream"] / path)
    land_on_main(
        world,
        "add the agent",
        {path: (ROOT / path).read_bytes() for path in AGENT_FILES},
    )
    code, summary = sync_live(world, capsys)
    assert code == 1
    assert summary["poll_agent"].startswith(
        "failed: com.trillium.talon-poll is loaded but not running"
    )
    assert summary["result"].endswith("the talon-poll agent needs a look")
    assert run(world["live"], "rev-parse", "HEAD") == run(
        world["upstream"], "rev-parse", "HEAD"
    )


# The world fixture replaces the step; the test of the whole sync puts it back.
START_ON_LOGIN_STEP = sync.sync_start_on_login
# What launchd and Talon's REPL answered on a Mac mini running macOS 26 and the public Talon release (0.4.0).
LOGIN_ITEM = f"gui/{os.getuid()}/com.talonvoice.TalonLauncher"
NOT_REGISTERED = (
    113,
    b"",
    b'Bad request.\nCould not find service "com.talonvoice.TalonLauncher" in domain for user gui: 501\n',
)
REGISTERED = (
    0,
    b"gui/501/com.talonvoice.TalonLauncher = {\n\tactive count = 0\n\tpath = (submitted by smd.99)\n"
    + b"\ttype = Submitted\n\tmanaged_by = com.apple.xpc.ServiceManagement\n\tstate = not running\n",
    b"",
)
REPL_TURNED_IT_ON = (
    b"Talon REPL | Python 3.11.4 (main, Jul 19 2023, 22:14:10) [Clang 14.0.0 (clang-1400.0.29.202)] on darwin)\n"
    + b'start_on_login {"ok": true, "app": "/Applications/Talon.app", "saved": true}\n'
)


@pytest.fixture
def mac(monkeypatch):
    """A Mac's launchd and Talon REPL as the sync reaches them. `registered` is whether launchd lists Talon's login
    item, `repl` holds each input sent to Talon's REPL, and `hung` makes the REPL time out. An answering REPL registers
    the login item, as Talon's did. Every other command runs for real."""
    state = {"registered": False, "repl": [], "hung": False}
    real_run = subprocess.run

    def run(argv, **kwargs):
        if argv[:2] == ["launchctl", "print"]:
            assert argv[2] == LOGIN_ITEM
            answer = REGISTERED if state["registered"] else NOT_REGISTERED
            return subprocess.CompletedProcess(argv, *answer)
        if argv == [str(sync.TALON_HOME / "bin" / "repl")]:
            state["repl"].append(kwargs["input"].decode())
            if state["hung"]:
                raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
            state["registered"] = True
            return subprocess.CompletedProcess(argv, 0, REPL_TURNED_IT_ON, b"")
        return real_run(argv, **kwargs)

    monkeypatch.setattr(sync.sys, "platform", "darwin")
    monkeypatch.setattr(sync.subprocess, "run", run)
    monkeypatch.setattr(sync, "talon_running", lambda: True)
    return state


def test_a_mac_whose_talon_does_not_start_at_login_has_it_turned_on(mac):
    """Intent: after a Mac restarts, Talon starts by itself at login, as it does on the MacBook. A Mac mini restarted
    and its Talon stayed off for six hours, because its Talon had no login item."""
    assert sync.sync_start_on_login() == "turned on"

    assert mac["registered"]
    [sent] = mac["repl"]
    # Talon's REPL runs one statement per line.
    assert sent.endswith("\n") and "\n" not in sent[:-1]
    compile(sent, "<talon repl>", "single")


def test_a_mac_whose_talon_already_starts_at_login_is_left_alone(mac):
    mac["registered"] = True

    assert sync.sync_start_on_login() == "on"

    assert mac["repl"] == []


def test_a_stopped_talon_cannot_register_its_login_item_and_the_sync_says_so(
    mac, monkeypatch
):
    """Only Talon's own process can register its login item, so with Talon stopped the sync names that."""
    monkeypatch.setattr(sync, "talon_running", lambda: False)

    assert sync.sync_start_on_login() == (
        "off: Talon is not running, and only Talon can register its own login item"
    )
    assert mac["repl"] == []


def test_a_hung_talon_repl_is_named(mac):
    """Talon's REPL can hang, as it does on a Talon that is quitting."""
    mac["hung"] = True

    assert (
        sync.sync_start_on_login() == "failed: Talon's REPL did not answer within 30 s"
    )
    assert not mac["registered"]


def test_a_mac_left_with_talon_off_at_login_fails_the_sync_after_the_move(
    world, mac, capsys, monkeypatch
):
    """Intent: a sync that leaves a Mac's Talon off at login says so, rather than reporting the Mac as done. This is
    the Mac mini after its restart: Talon stopped, and no login item to start it."""
    monkeypatch.setattr(sync, "sync_start_on_login", START_ON_LOGIN_STEP)
    monkeypatch.setattr(sync, "talon_running", lambda: False)
    land_on_main(world, "main moves on", {CSV_PATH: CSV_MAIN})

    code, summary = sync_live(world, capsys)

    assert code == 1
    assert summary["start_on_login"].startswith("off: Talon is not running")
    assert summary["result"] == (
        "moved; Talon is not running here (use --start to read a boot); Talon does not start at login here"
    )
    assert run(world["live"], "rev-parse", "HEAD") == run(
        world["upstream"], "rev-parse", "HEAD"
    )
