#!/usr/bin/env python3
"""Add Duet counts to the voice activity tail, or print a summary of it. Counts only.

    voice_stats.py add duet --words 120 --messages 4 [--at 2026-12-22T20:41:00-08:00]
    voice_stats.py summary --since 2026-12-22T14:00 [--until 2026-12-22T21:00]

A time without an offset is this computer's local time. Counts added after a session has ended need
--at with a time inside it, or they fall outside it.
"""

import argparse
import json
import socket
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from trillium.voice_activity import summary, tail  # noqa: E402


def _time(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone()


def _count(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("a count cannot be negative")
    return number


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dir", default="", help="tail folder, when not the default")
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add")
    add.add_argument("source", choices=["duet"])
    add.add_argument("--words", type=_count, required=True)
    add.add_argument("--messages", type=_count, required=True)
    add.add_argument(
        "--at",
        type=_time,
        help="a time inside the session, when it has ended; the default is now",
    )
    report = commands.add_parser("summary")
    report.add_argument("--since", type=_time, required=True)
    report.add_argument("--until", type=_time)
    args = parser.parse_args(argv)
    directory = tail.resolve_dir(args.dir)
    if args.command == "add":
        mac = socket.gethostname().split(".")[0]
        line = tail.event(
            "duet", "duet", mac, args.at, words=args.words, messages=args.messages
        )
        tail.append(directory, line)
        print(json.dumps(line))
    else:
        until = args.until or datetime.now().astimezone()
        print(json.dumps(summary.summarize(tail.read(directory, args.since, until))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
