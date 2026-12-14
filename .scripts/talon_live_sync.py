#!/usr/bin/env python3
"""Bring a Mac's live Talon checkout to origin/main, restart Talon and read the boot.

Run on each Mac that runs Talon after a merge (docs/live-sync.md). Stdlib only.

1. Save: when the checkout holds uncommitted files, or commits no remote branch has, push them to
   rescue/<host>-live-<time> on origin. The working tree is not touched to do this.
2. Move: switch to origin/main only when main already carries every local change (same bytes, or
   only formatting differs). Anything else is reported as blocked and the checkout stays as it is.
3. Restart Talon (when it is running, or with --start) and read talon.log: startup errors, modules
   that failed to import and were fine on the previous boot, and errors from drawing code.

Prints one JSON summary. Exit 0 when the checkout is on main and the boot is clean, 1 otherwise.
"""

import argparse
import ast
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
from pathlib import Path

TALON_HOME = Path.home() / ".talon"
DEFAULT_REPO = TALON_HOME / "user" / "trillium_talon"
TARGET = "origin/main"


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


def worktree_tree(repo):
    """The tree of HEAD plus every uncommitted and untracked (not ignored) file, built in a scratch index."""
    with tempfile.TemporaryDirectory() as tmp:
        # Some Macs wrap git to refuse a bare `git add -A`; this one stages into the scratch index only.
        env = dict(
            os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"), GIT_ALLOW_BARE_ADD="1"
        )
        git(repo, "read-tree", "HEAD", env=env)
        git(repo, "add", "-A", "--", ".", env=env)
        return git(repo, "write-tree", env=env).stdout.decode().strip()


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
    tree = worktree_tree(repo)
    here = out(repo, "diff", "--name-only", "--no-renames", "HEAD", tree).splitlines()
    on_remote = bool(out(repo, "branch", "-r", "--contains", head))
    base = out(repo, "merge-base", head, target)
    blocked, kept, take = [], [], []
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
        "kept_untracked": kept,
        "kept_on_disk": keep_on_disk,
        "take_main": take,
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
    paths = [t["path"] for t in p["take_main"]]
    present = [path for path in paths if blob(repo, TARGET, path) is not None]
    if present:
        git(repo, "checkout", TARGET, "--", *present)
    for path in paths:
        if path not in present and (Path(repo) / path).exists():
            git(repo, "rm", "-q", "--", path)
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
# The beta logs "DEBUG init: Talon Version" and "ERROR debug: <module> (...) import failed"; the public release drops
# the "init: " and "debug: " and logs no launch or startup-summary lines.
BOOT = re.compile(r" DEBUG (?:init: )?Talon Version: ")
BOOT_DONE = re.compile(r" init: Dispatched launch events")
STARTUP = re.compile(r" init: \[!\] (\d+) (error|warning)\(s\) during startup")
IMPORT_FAILED = re.compile(r" ERROR (?:debug: )?(\S+) \(.*\) import failed")
DRAW = re.compile(r"draw|canvas|skia", re.IGNORECASE)


def read_boot(lines):
    """Read one boot: the log lines from its 'Talon Version' line on.

    ERROR entries other than import failures are kept with whether they came after 'Dispatched launch events'
    (runtime) and whether the entry or its traceback names drawing code (a draw error).
    """
    boot = {"errors": None, "warnings": None, "import_failures": []}
    errors, done, entry = [], False, None
    for line in lines:
        stamp = STAMP.match(line)
        if not stamp:  # a traceback line of the entry above
            if entry is not None and DRAW.search(line):
                entry["draw"] = True
            continue
        entry = None
        if BOOT_DONE.search(line):
            done = True
        elif m := STARTUP.search(line):
            boot["errors" if m.group(2) == "error" else "warnings"] = int(m.group(1))
        elif m := IMPORT_FAILED.search(line):
            boot["import_failures"].append(m.group(1))
        elif stamp.group(1) == "ERROR":
            entry = {"line": line.strip()[:300], "draw": bool(DRAW.search(line))}
            entry["runtime"] = done
            errors.append(entry)
    boot["finished"] = done
    boot["draw_errors"] = [e["line"] for e in errors if e["draw"]]
    boot["runtime_errors"] = [e["line"] for e in errors if e["runtime"]]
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


def talon_running():
    return subprocess.run(["pgrep", "-x", "Talon"], capture_output=True).returncode == 0


def restart(start):
    """Restart a running Talon through its REPL (the repo's restart_talon action), or start a stopped one."""
    stamp = TALON_HOME / "launch_timestamp"
    before = stamp.read_text() if stamp.exists() else ""
    if talon_running():
        try:
            subprocess.run(
                [str(TALON_HOME / "bin" / "repl")],
                input=b"actions.user.restart_talon()\n",
                capture_output=True,
                timeout=30,
            )
        except subprocess.TimeoutExpired:
            pass  # the REPL can hang on the Talon it just quit; the launch stamp below is the proof
    elif start:
        subprocess.run(["open", "-a", "Talon"], check=True)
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

    A boot with no launch line (the public release) counts as loaded `quiet` seconds after it starts.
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
        help="restart Talon even when nothing moved, starting it when it is not running",
    )
    ap.add_argument(
        "--settle",
        type=float,
        default=20.0,
        help="seconds to watch for errors after the boot",
    )
    args = ap.parse_args(argv)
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
        log = TALON_HOME / "talon.log"
        offset = log.stat().st_size if log.exists() else 0
        if (not p["current"] or args.start) and restart(args.start):
            summary["boot"] = boot = verify(log, offset, args.settle)
            clean = (
                boot.get("read")
                and not boot["new_import_failures"]
                and not boot["draw_errors"]
            )
            summary["result"] = "live" if clean else "the boot needs a look"
        else:
            summary["result"] = (
                "already current; Talon not restarted"
                if p["current"]
                else "moved; Talon is not running here (use --start to read a boot)"
            )
            clean = True
    except (RuntimeError, subprocess.SubprocessError, OSError) as exc:
        summary["result"] = f"failed: {exc}"
        clean = False
    print(json.dumps(summary, indent=2))
    return 0 if clean else 1


if __name__ == "__main__":
    sys.exit(main())
