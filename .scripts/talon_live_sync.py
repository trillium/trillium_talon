#!/usr/bin/env python3
"""Bring a live Talon checkout to origin/main, restart Talon and read the boot.

Run on each computer that runs Talon after a merge (docs/live-sync.md). Stdlib only.

1. Save: when the checkout holds uncommitted files, or commits no remote branch has, push them to
   rescue/<host>-live-<time> on origin. The working tree is not touched to do this.
2. Move: switch to origin/main only when main already carries every local change (same bytes, or
   only formatting differs) and would overwrite no git-ignored local file with other contents.
   Anything else is reported as blocked and the checkout stays as it is.
3. Restart Talon (when it is running, or with --start on macOS) and read talon.log: whether the boot
   launched (and which callback stalled it when not), startup errors, modules that failed to import and
   were fine on the previous boot, and errors from drawing code.
4. On macOS, turn on Talon's own "Start on Login" when it is off, so Talon starts again after the Mac restarts.

Prints one JSON summary. Exit 0 when the checkout is on main, the boot is clean, the talon-poll agent did not fail and
Talon starts at login, 1 otherwise.
"""

import argparse
import ast
import contextlib
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime
from pathlib import Path, PurePosixPath

TALON_HOME = Path.home() / ".talon"
DEFAULT_REPO = TALON_HOME / "user" / "trillium_talon"
TARGET = "origin/main"
LINUX = sys.platform.startswith("linux")


def git(repo, *args, env=None, check=True):
    run = subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, env=env, check=False
    )
    if check and run.returncode != 0:
        raise RuntimeError(
            f"git {' '.join(args)}: {run.stderr.decode(errors='replace').strip()}"
        )
    return run


def out(repo, *args):
    return git(repo, *args).stdout.decode().strip()


def blob(repo, treeish, path):
    run = git(repo, "cat-file", "blob", f"{treeish}:{path}", check=False)
    return run.stdout if run.returncode == 0 else None


def _ast(src):
    tree = ast.parse(src)
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if (
            isinstance(body, list)
            and body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            # black re-indents docstrings; the text a reader sees is the same
            lines = body[0].value.value.strip().splitlines()
            body[0].value.value = "\n".join(line.strip() for line in lines)
    return ast.dump(tree)


def _lines(data):
    return Counter(
        line.strip() for line in data.decode("utf-8", "replace").splitlines()
    )


def carried(path, base, local, main):
    """Whether main already holds the local change to `path`: base -> local, each None when absent.

    Returns the reason as a word, or None when main lacks some of it.
    """
    if local == main:
        return "same"
    if local is None or main is None:
        return None
    if path.endswith(".py"):
        try:
            if _ast(local) == _ast(main):
                return "formatting"
        except (SyntaxError, ValueError):
            pass
    if re.sub(rb"\s+", b"", local) == re.sub(rb"\s+", b"", main):
        return "formatting"
    if path.endswith(".py"):
        return None  # code that differs beyond formatting is for a person to judge (--accept)
    # Other files (lists, .talon rules, docs) are line-shaped: carried when every line the local change added is in
    # main as often, and every line it removed is gone as far.
    b, l, m = _lines(base or b""), _lines(local), _lines(main)
    for line in set(b) | set(l):
        mine, theirs = l[line] - b[line], m[line] - b[line]
        if (mine > 0 and theirs < mine) or (mine < 0 and theirs > mine):
            return None
    return "main-has-every-line"


def names(listing):
    """The paths in a git listing made with -z, which keeps git from quoting the unusual ones."""
    return [os.fsdecode(name) for name in listing.stdout.split(b"\0") if name]


def worktree(repo):
    """The tree of HEAD plus every uncommitted and untracked file, built in a scratch index, and the ignored files it
    leaves out."""
    with tempfile.TemporaryDirectory() as tmp:
        # Some Macs wrap git to refuse a bare `git add -A`; this one stages into the scratch index only.
        env = dict(
            os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"), GIT_ALLOW_BARE_ADD="1"
        )
        git(repo, "read-tree", "HEAD", env=env)
        git(repo, "add", "-A", "--", ".", env=env)
        ignored = git(repo, "ls-files", "-z", "-o", "-i", "--exclude-standard", env=env)
        return git(repo, "write-tree", env=env).stdout.decode().strip(), names(ignored)


def ignored_in_the_way(repo, ignored, target):
    """The ignored local files that a switch to `target` would lose.

    Git refuses to switch over an untracked file but overwrites an ignored one. It also deletes an ignored file where
    `target` has a folder, and an ignored folder where `target` has a file.
    """
    # Folded because a Mac's disk usually takes Model.pkl and model.pkl for one file.
    main = {
        name.casefold(): name
        for name in names(git(repo, "ls-tree", "-r", "-z", "--name-only", target))
    }
    folders = {str(parent) for name in main for parent in PurePosixPath(name).parents}
    lost = []
    for path in ignored:
        here = PurePosixPath(path.casefold())
        if str(here) in main:
            file = Path(repo) / path
            if file.is_symlink():
                local = os.fsencode(os.readlink(file))
            else:
                # Git lists a repository nested in this one as a single folder.
                local = file.read_bytes() if file.is_file() else None
            if local != blob(repo, target, main[str(here)]):
                lost.append(path)
        elif str(here) in folders or any(str(p) in main for p in here.parents):
            lost.append(path)
    return lost


def ignored_on(repo, treeish, paths):
    """The paths that `treeish`'s .gitignore files, with this clone's own excludes, ignore."""
    if not paths:
        return []
    git_dir = out(repo, "rev-parse", "--absolute-git-dir")
    with tempfile.TemporaryDirectory() as tmp:
        # check-ignore reads .gitignore files from a work tree, so lay out the target's own beside nothing else.
        for name in out(repo, "ls-tree", "-r", "--name-only", treeish).splitlines():
            if name == ".gitignore" or name.endswith("/.gitignore"):
                dest = Path(tmp) / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(blob(repo, treeish, name))
        run = git(
            tmp,
            f"--git-dir={git_dir}",
            f"--work-tree={tmp}",
            "check-ignore",
            "--no-index",
            "--",
            *paths,
            check=False,
        )
        if run.returncode not in (0, 1):
            raise RuntimeError(
                f"git check-ignore: {run.stderr.decode(errors='replace').strip()}"
            )
        return run.stdout.decode().splitlines()


def plan(repo, accept=()):
    head = out(repo, "rev-parse", "HEAD")
    target = out(repo, "rev-parse", TARGET)
    branch = out(repo, "branch", "--show-current") or None
    tree, ignored = worktree(repo)
    here = out(repo, "diff", "--name-only", "--no-renames", "HEAD", tree).splitlines()
    on_remote = bool(out(repo, "branch", "-r", "--contains", head))
    base = out(repo, "merge-base", head, target)
    # Reported and never pushed: the rescue branch is as public as origin, and the ignore rules cover private files.
    in_the_way = ignored_in_the_way(repo, ignored, target)
    blocked = [path for path in in_the_way if path not in accept]
    kept, take = [], []
    for path in out(
        repo, "diff", "--name-only", "--no-renames", base, tree
    ).splitlines():
        local, main = blob(repo, tree, path), blob(repo, target, path)
        tracked_at_head = blob(repo, "HEAD", path) is not None
        # Untracked here and absent from main: switching branches leaves it in place.
        if main is None and local is not None and not tracked_at_head:
            kept.append(path)
            continue
        why = (
            "accepted"
            if path in accept
            else carried(path, blob(repo, base, path), local, main)
        )
        if why is None:
            blocked.append(path)
        elif local != main:
            take.append({"path": path, "why": why})
    same = [
        path
        for path in here
        if (theirs := blob(repo, target, path)) is not None
        and theirs == blob(repo, tree, path)
    ]
    # Files main stopped tracking and now ignores (the parrot model) would be deleted by the checkout; they stay on disk,
    # untracked, as main means them to. A local edit to one is in the diff above and handled there.
    handled = set(blocked) | {t["path"] for t in take} | set(kept)
    untracked_by_main = [
        path
        for path in out(
            repo, "diff", "--name-only", "--no-renames", "--diff-filter=D", head, target
        ).splitlines()
        if path not in handled and (Path(repo) / path).is_file()
    ]
    keep_on_disk = ignored_on(repo, target, untracked_by_main)
    # Untracked files main lacks stay in place through the move, so they alone need no rescue branch.
    dirty = any(path not in kept for path in here)
    return {
        "head": head,
        "branch": branch,
        "target": target,
        "tree": tree,
        "dirty": dirty,
        "needs_rescue": dirty or not on_remote,
        "current": head == target and not dirty,
        "blocked": blocked,
        "ignored_in_the_way": in_the_way,
        "kept_untracked": kept,
        "kept_on_disk": keep_on_disk,
        "take_main": take,
        "same_as_main": same,
    }


def rescue(repo, p, host):
    commit = p["head"]
    if p["dirty"]:
        msg = f"rescue: live Talon checkout on {host} before moving to main"
        commit = out(repo, "commit-tree", p["tree"], "-p", p["head"], "-m", msg)
    name = f"rescue/{host}-live-{datetime.now():%Y-%m-%d-%H%M}"
    git(repo, "push", "origin", f"{commit}:refs/heads/{name}")
    remote = out(repo, "ls-remote", "origin", f"refs/heads/{name}").split()
    if not remote or remote[0] != commit:
        raise RuntimeError(f"{name} is not on origin at {commit}")
    return {"branch": name, "commit": commit}


def move(repo, p):
    if p["same_as_main"]:
        # Git refuses to switch over an untracked or edited file even when its bytes are main's. With main's entry in the
        # index it keeps the file, so Talon has nothing to reload. First, so a failure here leaves every file as it was.
        git(repo, "restore", "--staged", "--source", TARGET, "--", *p["same_as_main"])
    paths = [t["path"] for t in p["take_main"]]
    present = [path for path in paths if blob(repo, TARGET, path) is not None]
    if present:
        git(repo, "checkout", TARGET, "--", *present)
    for path in paths:
        if path not in present and (Path(repo) / path).exists():
            # A path main deleted is taken only when accepted by hand, and its local bytes are on the rescue branch by
            # now, so -f: without it git refuses to remove a file edited here and the move stops half done.
            git(repo, "rm", "-q", "-f", "--", path)
    keep = p["kept_on_disk"]
    if not keep:
        git(repo, "checkout", "-B", "main", TARGET)
    else:
        # Taken out of the index they are untracked files the old .gitignore does not ignore, which checkout refuses to
        # remove; excluding them for this one checkout lets it go ahead and leave them in place.
        git(repo, "rm", "-q", "--cached", "--", *keep)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                excludes = Path(tmp) / "exclude"
                excludes.write_text(
                    "".join(
                        "/" + re.sub(r"([\\*?\[\]!# ])", r"\\\1", path) + "\n"
                        for path in keep
                    )
                )
                git(
                    repo,
                    "-c",
                    f"core.excludesFile={excludes}",
                    "checkout",
                    "-B",
                    "main",
                    TARGET,
                )
        except RuntimeError:
            git(repo, "reset", "-q", "--", *keep)
            raise
    git(repo, "branch", "--set-upstream-to", TARGET, "main")
    return out(repo, "rev-parse", "HEAD")


STAMP = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+ +([A-Z]+) ")
# The beta writes "DEBUG init: Talon Version", "DEBUG init: Dispatched launch events", "ERROR init: [!] 5 error(s)
# during startup" and "ERROR debug: <module> (...) import failed". The public release (0.4.0) writes the same lines
# without the "init: " and "debug: ", and "WARNING" where the beta writes "WARN".
BOOT = re.compile(r" DEBUG (?:init: )?Talon Version: ")
BOOT_DONE = re.compile(r" DEBUG (?:init: )?Dispatched launch events")
STARTUP = re.compile(r" (?:init: )?\[!\] (\d+) (error|warning)\(s\) during startup")
IMPORT_FAILED = re.compile(r" ERROR (?:debug: )?(\S+) \(.*\) import failed")
DRAW = re.compile(r"draw|canvas|skia", re.IGNORECASE)
# Talon's watchdog warns once a callback has run 2 s ("[watchdog] "monitor" @2.0s", with its stack) and every 2 s after
# that with " (stalled)" and no stack. The stack's "# loader thread" and "# 'ready' user.x.y:monitor()" lines name
# where it runs.
WATCHDOG = re.compile(r'\[watchdog\] "([^"]+)" @([\d.]+)s( \(stalled\))?')
THREAD = re.compile(r"# (\w+) thread\s*$")
DISPATCH = re.compile(r"# '([^']+)' (\S+\(\))")


def read_boot(lines):
    """Read one boot: the log lines from its 'Talon Version' line on.

    ERROR entries other than import failures are kept with whether they came after 'Dispatched launch events'
    (runtime) and whether the entry or its traceback names drawing code (a draw error). `stalled` lists each callback
    the watchdog called stalled before that line, longest first.
    """
    boot = {"errors": None, "warnings": None, "import_failures": []}
    errors, done, entry = [], False, None
    stalls, latest, watch = [], {}, None
    for line in lines:
        stamp = STAMP.match(line)
        if not stamp:  # a traceback line of the entry above
            if entry is not None and DRAW.search(line):
                entry["draw"] = True
            if watch is not None and (m := THREAD.search(line)):
                watch["thread"] = m.group(1)
            # Nested dispatches each log a line; keep the one whose callback the watchdog named, else the innermost.
            elif (
                watch is not None
                and (m := DISPATCH.search(line))
                and not (watch["callback"] or "").endswith(f":{watch['name']}()")
            ):
                watch["event"], watch["callback"] = m.groups()
            continue
        entry = watch = None
        if BOOT_DONE.search(line):
            done = True
        elif m := STARTUP.search(line):
            boot["errors" if m.group(2) == "error" else "warnings"] = int(m.group(1))
        elif m := IMPORT_FAILED.search(line):
            boot["import_failures"].append(m.group(1))
        elif not done and (m := WATCHDOG.search(line)):
            name, seconds, stalled = m.group(1), float(m.group(2)), bool(m.group(3))
            if stalled and name in latest:
                latest[name].update(seconds=seconds, stalled=True)
            else:
                watch = latest[name] = {"name": name, "seconds": seconds}
                watch.update(stalled=stalled, thread=None, event=None, callback=None)
                stalls.append(watch)
        elif stamp.group(1) == "ERROR":
            entry = {"line": line.strip()[:300], "draw": bool(DRAW.search(line))}
            entry["runtime"] = done
            errors.append(entry)
    boot["finished"] = done
    boot["draw_errors"] = [e["line"] for e in errors if e["draw"]]
    boot["runtime_errors"] = [e["line"] for e in errors if e["runtime"]]
    longest = {}
    for s in stalls:
        if s["stalled"]:
            key = (s["callback"] or s["name"], s["event"], s["thread"])
            longest[key] = max(longest.get(key, 0.0), s["seconds"])
    boot["stalled"] = [
        {"callback": callback, "event": event, "thread": thread, "seconds": seconds}
        for (callback, event, thread), seconds in sorted(
            longest.items(), key=lambda item: -item[1]
        )
    ]
    return boot


def last_boot(text):
    lines = text.splitlines()
    starts = [i for i, line in enumerate(lines) if BOOT.search(line)]
    return read_boot(lines[starts[-1] :]) if starts else None


def read_log(log, start=0, end=None):
    with open(log, "rb") as f:
        f.seek(start)
        data = f.read() if end is None else f.read(end - start)
    return data.decode("utf-8", "replace")


def sync_poll_agent(repo):
    """Install or refresh the talon-poll launchd agent from the checkout when
    its installed copy is missing or differs, and start it when it is not
    running (docs/poll-agent.md). Runs before the restart so Talon boots with
    its feed already being written. Returns "current" (same copy, running),
    "installed", "started: it was not running", "skipped" (not macOS) or
    "failed: ...", and never raises: a broken agent must not block moving Talon
    to main."""
    if sys.platform != "darwin":
        return "skipped"
    repo = Path(repo)
    dest = Path.home() / ".local" / "share" / "talon-poll-agent"
    plist = Path.home() / "Library" / "LaunchAgents" / "com.trillium.talon-poll.plist"
    pairs = [
        (repo / ".scripts" / "talon_poll_agent.py", dest / "talon_poll_agent.py"),
        (
            repo / "trillium" / "plugin" / "twitch" / "twitch_auth.py",
            dest / "twitch_auth.py",
        ),
    ]
    try:
        installer = repo / ".scripts" / "install_poll_agent.sh"
        if not installer.exists():
            return "skipped"
        same = plist.exists() and all(
            b.exists() and a.read_bytes() == b.read_bytes() for a, b in pairs
        )
        if same:
            status = subprocess.run(
                [str(installer), "status"], capture_output=True, timeout=30
            )
            if status.returncode == 0:
                return "current"
        subprocess.run(
            [str(installer), "install"], check=True, capture_output=True, timeout=60
        )
        return "started: it was not running" if same else "installed"
    except subprocess.CalledProcessError as exc:
        why = exc.stderr.decode(errors="replace").strip()
        return f"failed: {why or exc}"
    except Exception as exc:
        return f"failed: {exc}"


LOGIN_ITEM = "com.talonvoice.TalonLauncher"
# Talon's own "Start on Login" menu item, replayed inside Talon through its REPL. macOS registers a login item only for
# the app bundle that holds it (Talon.app/Contents/Library/LoginItems), so these calls have to come from Talon's own
# process. The menu item also saves the running Talon.app's path as Talon's startOnLoginPath setting.
TURN_ON_AT_LOGIN = r"""
import ctypes, json
P = ctypes.c_void_p
cf = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
cs = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreServices.framework/CoreServices")
sm = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/ServiceManagement.framework/ServiceManagement")
cf.CFBundleGetMainBundle.restype = P
cf.CFBundleCopyBundleURL.restype = P
cf.CFBundleCopyBundleURL.argtypes = [P]
cf.CFURLGetFileSystemRepresentation.argtypes = [P, ctypes.c_bool, ctypes.c_char_p, ctypes.c_long]
cf.CFURLCreateFromFileSystemRepresentation.restype = P
cf.CFURLCreateFromFileSystemRepresentation.argtypes = [P, ctypes.c_char_p, ctypes.c_long, ctypes.c_bool]
cf.CFStringCreateWithCString.restype = P
cf.CFStringCreateWithCString.argtypes = [P, ctypes.c_char_p, ctypes.c_uint32]
cf.CFPreferencesSetAppValue.argtypes = [P, P, P]
cf.CFPreferencesAppSynchronize.restype = ctypes.c_bool
cf.CFPreferencesAppSynchronize.argtypes = [P]
cs.LSRegisterURL.restype = ctypes.c_int32
cs.LSRegisterURL.argtypes = [P, ctypes.c_bool]
sm.SMLoginItemSetEnabled.restype = ctypes.c_bool
sm.SMLoginItemSetEnabled.argtypes = [P, ctypes.c_bool]
cfstr = lambda text: cf.CFStringCreateWithCString(None, text.encode(), 0x08000100)
buf = ctypes.create_string_buffer(4096)
cf.CFURLGetFileSystemRepresentation(cf.CFBundleCopyBundleURL(cf.CFBundleGetMainBundle()), True, buf, len(buf))
app = buf.value.decode()
helper = (app + "/Contents/Library/LoginItems/TalonLauncher.app").encode()
status = cs.LSRegisterURL(cf.CFURLCreateFromFileSystemRepresentation(None, helper, len(helper), True), True)
if status:
    result = {"ok": False, "why": f"LSRegisterURL answered {status} for {helper.decode()}"}
elif not sm.SMLoginItemSetEnabled(cfstr("com.talonvoice.TalonLauncher"), True):
    result = {"ok": False, "why": "SMLoginItemSetEnabled refused com.talonvoice.TalonLauncher"}
else:
    cf.CFPreferencesSetAppValue(cfstr("startOnLoginPath"), cfstr(app), cfstr("com.talonvoice.Talon"))
    result = {"ok": True, "app": app, "saved": cf.CFPreferencesAppSynchronize(cfstr("com.talonvoice.Talon"))}
print("start_on_login " + json.dumps(result))
"""


def login_item_registered():
    run = subprocess.run(
        ["launchctl", "print", f"gui/{os.getuid()}/{LOGIN_ITEM}"],
        capture_output=True,
        timeout=10,
    )
    return run.returncode == 0


def sync_start_on_login():
    """Make Talon start by itself when this Mac's user logs in, as Talon's "Start on Login" menu item does.

    Returns "on" (its login item is already registered), "turned on", "skipped" (not macOS), "off: ..." when Talon is
    not running to register it, or "failed: ..." with the reason, and never raises: a Mac whose Talon does not start
    at login stays off after its next restart until someone starts it, but that must not block the move to main.
    """
    if sys.platform != "darwin":
        return "skipped"
    try:
        if login_item_registered():
            return "on"
        if not talon_running():
            return "off: Talon is not running, and only Talon can register its own login item"
        answer = subprocess.run(
            [str(TALON_HOME / "bin" / "repl")],
            # The REPL reads one statement per line.
            input=f"exec({TURN_ON_AT_LOGIN!r})\n".encode(),
            capture_output=True,
            timeout=30,
        )
        said = [
            json.loads(line.removeprefix("start_on_login "))
            for line in answer.stdout.decode(errors="replace").splitlines()
            if line.startswith("start_on_login ")
        ]
        if not said:
            last = answer.stderr.decode(errors="replace").strip().splitlines()
            why = f": {last[-1]}" if last else ""
            return f"failed: Talon's REPL gave no answer{why}"
        if not said[-1]["ok"]:
            return f"failed: {said[-1]['why']}"
        for _ in range(10):
            if login_item_registered():
                return "turned on"
            time.sleep(0.5)
        return f"failed: Talon registered its login item, but launchd does not list {LOGIN_ITEM}"
    except subprocess.TimeoutExpired:
        return "failed: Talon's REPL did not answer within 30 s"
    except Exception as exc:
        return f"failed: {exc}"


def talon_running():
    """Whether a Talon answers this home's REPL socket, the one ~/.talon/bin/repl and so restart() talk to.

    Not the process name: a test copy of Talon under its own HOME has the same name, and can have the same bundle id,
    but a socket of its own. A socket file that a stopped Talon left behind refuses the connection.
    """
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as repl:
        repl.settimeout(5)
        try:
            repl.connect(str(TALON_HOME / ".sys" / "repl.sock"))
        except (FileNotFoundError, ConnectionRefusedError):
            return False
    return True


def home_app():
    """The Talon.app that last ran on this home, or /Applications/Talon.app when none names itself.

    Talon writes its Contents/Resources folder to ~/.talon/bin/.resources at each boot. A test copy writes its own
    there, under its own HOME.
    """
    try:
        resources = (TALON_HOME / "bin" / ".resources").read_text().strip()
    except OSError:
        return "/Applications/Talon.app"
    app = Path(resources).parent.parent
    return (
        str(app) if app.suffix == ".app" and app.is_dir() else "/Applications/Talon.app"
    )


def not_restarted(current, running):
    """The result line when the sync leaves Talon as it is."""
    if current:
        return "already current; Talon not restarted"
    if not LINUX:
        return "moved; Talon is not running here (use --start to read a boot)"
    if running:
        return "moved; Talon is running and reloads changed files itself (the sync restarts Talon only on macOS)"
    return "moved; Talon is not running here and starts on Linux only by hand"


def restart(start):
    """Restart a running Talon through its REPL (the repo's restart_talon action), or start a stopped one."""
    stamp = TALON_HOME / "launch_timestamp"
    before = stamp.read_text() if stamp.exists() else ""
    if talon_running():
        # The REPL can hang on the Talon it just quit; the launch stamp below is the proof.
        with contextlib.suppress(subprocess.TimeoutExpired):
            subprocess.run(
                [str(TALON_HOME / "bin" / "repl")],
                input=b"actions.user.restart_talon()\n",
                capture_output=True,
                timeout=30,
            )
    elif start:
        # By path, not by the name every copy of Talon shares; -n, since a copy running from this same app under another
        # HOME would otherwise only be brought to the front.
        # open hands the app its own variables, and those of a shell that runs this can hold a sign-in token that every
        # program Talon starts would inherit. macOS adds the login session's variables itself.
        subprocess.run(
            ["/usr/bin/open", "-n", home_app()],
            env={"HOME": str(TALON_HOME.parent)},
            check=True,
        )
    else:
        return False
    for _ in range(120):
        if stamp.exists() and stamp.read_text() != before:
            return True
        time.sleep(0.5)
    raise RuntimeError("Talon did not write a new launch_timestamp within 60 s")


def previous_boot(log, offset):
    """The boot before this restart: earlier in talon.log, else in the newest rotated log (talon.log.1, ...) with one."""
    boot = last_boot(read_log(log, 0, offset)) if offset else None
    n = 1
    while boot is None and log.with_name(f"{log.name}.{n}").exists():
        boot = last_boot(read_log(log.with_name(f"{log.name}.{n}")))
        n += 1
    return boot


def verify(log, offset, settle, quiet=45):
    """Wait for the new boot, watch `settle` more seconds, and compare it with the previous boot.

    A boot that logs no launch line `quiet` seconds after it starts is read as it stands, with `finished` false. Both
    releases log the line; public 0.4.0 boots where a user script's 'ready' callback stalled ("[watchdog] ...
    (stalled)") never did.
    """
    previous = previous_boot(log, offset)
    deadline, seen = time.time() + 120, None
    while True:
        start = (
            offset if log.stat().st_size >= offset else 0
        )  # a rotated log starts again
        boot = last_boot(read_log(log, start))
        if boot and boot["finished"]:
            break
        if boot and seen is None:
            seen = time.time()
        if seen is not None and time.time() - seen >= quiet:
            break
        if time.time() > deadline:
            return {"read": False}
        time.sleep(1)
    time.sleep(settle)
    boot = last_boot(read_log(log, start))
    before = set(previous["import_failures"]) if previous else set()
    boot["read"] = True
    boot["new_import_failures"] = sorted(set(boot["import_failures"]) - before)
    boot["previous_boot_errors"] = previous["errors"] if previous else None
    return boot


def verdict(boot):
    """The summary's `result` for a boot verify() read: "live", or that it needs a look.

    A boot that never logged its launch line is not live whatever else it shows, and the reason names the callback
    that stalled longest, as the watchdog last reported it.
    """
    if boot.get("read") and not boot["finished"]:
        why = "the boot needs a look: Talon logged no launch line"
        if boot["stalled"]:
            s = boot["stalled"][0]
            why += f"; the '{s['event']}' callback" if s["event"] else "; the callback"
            why += f" {s['callback']} stalled {s['seconds']:g} s"
            why += f" on the {s['thread']} thread" if s["thread"] else ""
        return why
    clean = (
        boot.get("read") and not boot["new_import_failures"] and not boot["draw_errors"]
    )
    return "live" if clean else "the boot needs a look"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", default=str(DEFAULT_REPO))
    ap.add_argument(
        "--accept",
        action="append",
        default=[],
        help="a path checked by hand: take main's version",
    )
    ap.add_argument(
        "--dry-run", action="store_true", help="fetch and report; change nothing"
    )
    ap.add_argument(
        "--start",
        action="store_true",
        help="restart Talon even when nothing moved, starting it when it is not running (macOS only)",
    )
    ap.add_argument(
        "--settle",
        type=float,
        default=20.0,
        help="seconds to watch for errors after the boot",
    )
    args = ap.parse_args(argv)
    if args.start and LINUX:
        # The Linux build has no standard launcher: its path and the desktop session it needs
        # differ per computer (docs/linux.md), so the sync does not guess how to start it.
        ap.error(
            "--start cannot start Talon on Linux; start it from the desktop session"
        )
    repo, host = args.repo, socket.gethostname().split(".")[0].lower()
    summary = {"host": host, "repo": repo}
    try:
        git(repo, "fetch", "--quiet", "origin")
        p = plan(repo, set(args.accept))
        summary.update(plan=p)
        if args.dry_run:
            print(json.dumps(summary, indent=2))
            return 0
        if not p["current"] and p["needs_rescue"]:
            summary["rescue"] = rescue(repo, p, host)
        if p["blocked"]:
            summary["result"] = "blocked: main lacks local changes; nothing moved"
            print(json.dumps(summary, indent=2))
            return 1
        summary["now_at"] = p["head"] if p["current"] else move(repo, p)
        summary["poll_agent"] = sync_poll_agent(repo)
        log = TALON_HOME / "talon.log"
        offset = log.stat().st_size if log.exists() else 0
        # Linux: the restart_talon action's launcher path is not where every computer keeps
        # Talon, and a running Talon reloads changed files itself, so it is left alone there.
        if not LINUX and (not p["current"] or args.start) and restart(args.start):
            summary["boot"] = boot = verify(log, offset, args.settle)
            summary["result"] = verdict(boot)
            clean = summary["result"] == "live"
        else:
            summary["result"] = not_restarted(p["current"], talon_running())
            clean = True
        # After the restart, so a Talon that --start just started can register its login item.
        summary["start_on_login"] = sync_start_on_login()
        if summary["start_on_login"] not in ("on", "turned on", "skipped"):
            summary["result"] += "; Talon does not start at login here"
            clean = False
        if summary["poll_agent"].startswith("failed"):
            summary["result"] += "; the talon-poll agent needs a look"
            clean = False
    except (RuntimeError, subprocess.SubprocessError, OSError) as exc:
        summary["result"] = f"failed: {exc}"
        clean = False
    print(json.dumps(summary, indent=2))
    return 0 if clean else 1


if __name__ == "__main__":
    sys.exit(main())
