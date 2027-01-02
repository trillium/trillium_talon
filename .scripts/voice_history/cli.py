"""Find, delete and keep up to date what you said to Talon and your dictation apps.

Everything stays on this computer. Only `search` shows what you said, and only in a terminal.
"""

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from . import access, agent, erase, importer
from . import db as dbm
from .query import Query, search


def _problems(results):
    return [f"{r.name}: {r.note}" for r in results if r.status == "error"]


def cmd_import(a, src):
    access.close(access.private_paths(src, a.db))
    db = dbm.connect(a.db)
    log = (lambda *_: None) if a.quiet else print
    with dbm.alone(a.db):
        problems = _problems(importer.run_import(db, src, full=a.full, log=log))
    for problem in problems:
        print(importer.now_iso(), problem, file=sys.stderr)
    return 1 if problems else 0


def cmd_install(a, src):
    # First, so the job's log has its private folder and a failure shows here.
    failed = cmd_import(a, src)
    agent.install(src.home, Path(a.db).parent / "import.log")
    print(f"{agent.LABEL} imports every hour")
    return failed


def cmd_uninstall(a, src):
    agent.uninstall(src.home)
    print(f"removed {agent.LABEL}; the index stays at {a.db}")
    return 0


def cmd_status(a, src):
    db = dbm.connect_ro(a.db)
    count, newest = db.execute("SELECT count(*), max(ts) FROM events").fetchone()
    last = db.execute("SELECT value FROM meta WHERE key = 'last_import'").fetchone()
    still_open = [str(p) for p in access.private_paths(src, a.db) if access.is_open(p)]
    print(f"{count:,} Talon phrases, the newest from {newest}")
    for tool, n in db.execute(
        "SELECT source, count(*) FROM dictations WHERE source != 'talon_voice' GROUP BY 1"
    ):
        print(f"{n:,} dictations from {tool}")
    print(f"last import {last[0] if last else 'never'}")
    print(f"hourly import {'on' if agent.is_loaded() else 'OFF'}")
    print("open to other accounts:", ", ".join(still_open) or "nothing")
    return 1 if still_open else 0


def _query(a):
    return Query.make(" ".join(a.words), a.on, a.since, a.until, a.app)


def _current(a, src):
    """The index, with everything said up to now."""
    db = dbm.connect(a.db, create=False)
    with dbm.alone(a.db):
        importer.run_import(db, src, log=lambda *_: None, only=importer.LIVE)
    return db


def _delete(a, db, src, query):
    with dbm.alone(a.db):
        return erase.sweep(db, src, query, apply=True)


def cmd_search(a, src):
    if not sys.stdout.isatty():
        # A pipe is how a program, such as an AI agent, would collect what you said.
        sys.exit("search shows what you said, so it only answers in a terminal")
    total, rows = search(_current(a, src), _query(a), a.limit)
    for row in rows:
        where = f"{row['tool']}, {row['app']}" if row["app"] else row["tool"]
        print(f"{row['ts'][:16].replace('T', ' ')}  {row['text']}  ({where})")
    print(f"{len(rows):,} of {total:,}")
    return 0


def cmd_delete(a, src):
    query = _query(a)
    if not query:
        sys.exit("say what to delete: words, --on, --since, --until or --app")
    db = _current(a, src)
    counts, problems = erase.sweep(db, src, query)
    _report(counts, problems)
    if not counts:
        return 1 if problems else 0
    if not a.yes and input("Delete these for good? Type delete: ") != "delete":
        print("nothing deleted")
        return 1
    _, problems = _delete(a, db, src, query)
    print("deleted")
    _report({}, problems)
    return 1 if problems else 0


def _report(counts, problems):
    for place, n in counts.items():
        print(f"{n:>8,}  {place}")
    for problem in problems:
        print("could not read", problem)


def cmd_talon(a, src):
    """One JSON request on stdin, one JSON answer on stdout.

    Not arguments: every account on the computer can list those.
    """
    ask = json.load(sys.stdin)
    query = Query.make(
        *(ask.get(part, "") for part in ("words", "when", "since", "until", "app"))
    )
    db = _current(a, src)
    if ask["do"] == "search":
        total, rows = search(db, query, ask["limit"], ask["offset"])
        answer = {"total": total, "rows": rows}
    else:
        counts, problems = (
            _delete(a, db, src, query)
            if ask["do"] == "delete"
            else erase.sweep(db, src, query)
        )
        # The dates, not "today": a yes given after midnight must not mean another day.
        answer = {"counts": counts, "problems": problems, "query": asdict(query)}
    json.dump(answer, sys.stdout)
    return 0


def main(argv=None, src=None):
    parser = argparse.ArgumentParser(prog="voice-history", description=__doc__)
    parser.add_argument("--db", default=dbm.DEFAULT_DB, help="the index (%(default)s)")
    sub = parser.add_subparsers(dest="command", required=True)

    def command(name, run, about):
        made = sub.add_parser(name, help=about)
        made.set_defaults(run=run)
        return made

    for name, run, about in (
        ("import", cmd_import, "read what is new from every source"),
        ("install", cmd_install, "import now, then every hour"),
    ):
        made = command(name, run, about)
        made.add_argument(
            "--full", action="store_true", help="read Talon's log from its start"
        )
        made.add_argument("--quiet", action="store_true", help="print only problems")
    command("uninstall", cmd_uninstall, "stop the hourly import; keeps the index")
    command("status", cmd_status, "counts and dates, never words")
    command("talon", cmd_talon, "answer the history voice commands")

    for name, run, about in (
        ("search", cmd_search, "list what you said, newest first"),
        ("delete", cmd_delete, "delete what you said, everywhere it is kept"),
    ):
        made = command(name, run, about)
        made.add_argument("words", nargs="*", help="words said in this order")
        made.add_argument(
            "--on", default="", help="today, monday, last week or 2026-12-24"
        )
        made.add_argument("--since", default="", help="2026-12-24")
        made.add_argument("--until", default="", help="2026-12-31")
        made.add_argument("--app", default="", help="part of the app's name")
        if name == "search":
            made.add_argument("--limit", type=int, default=50)
        else:
            made.add_argument(
                "--yes", action="store_true", help="delete without asking"
            )

    a = parser.parse_args(argv)
    try:
        return a.run(a, src or importer.Sources())
    except ValueError as error:
        sys.exit(f"voice-history: {error}")
