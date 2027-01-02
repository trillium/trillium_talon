"""Read macOS's authd log to name the program behind an admin prompt.

authd writes one engine number per authorization request. The lines this
reads, as authd writes them on macOS 26.3:

  Process <path> (PID <n>) evaluates <k> rights with flags <hex> (engine <e>, token <t>): ( "<right>" ... )
  engine <e>: running mechanism builtin:authenticate (1 of 3)      <- the prompt is up
  Succeeded authorizing right '<right>' by client '<path>' [<pid>] ... (engine <e>)

The "evaluates" line is info level: `log show` keeps it for minutes, not days.
Pure parsing plus a non-blocking `log show` runner; no Talon import.
"""

import contextlib
import json
import os
import re
import subprocess
import tempfile
import time

LOG = "/usr/bin/log"

EVALUATES = re.compile(
    r"Process (?P<path>.+?) \(PID (?P<pid>\d+)\) evaluates (?P<count>\d+) rights "
    + r"with flags [0-9A-Fa-f]+ \(engine (?P<engine>\d+), token \d+\): \((?P<rights>.*)\)",
    re.DOTALL,
)
MECHANISM = re.compile(
    r"^engine (?P<engine>\d+): running mechanism (?P<mechanism>\S+) \((?P<step>\d+) of (?P<steps>\d+)\)"
)
OUTCOME = re.compile(
    r"^(?P<outcome>Succeeded authorizing|Failed to authorize|Sandbox denied authorizing) "
    + r"right '(?P<right>[^']+)' by client '(?P<client>[^']+)' \[(?P<pid>\d+)\]"
)
ENGINE_AT_END = re.compile(r"\(engine (?P<engine>\d+)\)\s*$")
_RIGHT = re.compile(r'"([^"]+)"')


def log_show_argv(seconds):
    """argv to read the last `seconds` of authd's own lines, one JSON object per line."""
    return [
        LOG,
        "show",
        "--last",
        f"{int(seconds)}s",
        "--predicate",
        'process == "authd" AND category == "authd"',
        "--info",
        "--style",
        "ndjson",
    ]


def parse_ndjson(lines):
    """(timestamp, message) for each log entry that has a message."""
    events = []
    for line in lines:
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        message = entry.get("eventMessage")
        if message:
            events.append((entry.get("timestamp", ""), message))
    return events


def requests(events):
    """Authorization requests by engine number, in the order authd saw them."""
    by_engine = {}

    def engine(number):
        return by_engine.setdefault(
            number,
            {
                "engine": number,
                "client": "",
                "pid": None,
                "rights": [],
                "started": "",
                "prompted": "",
                "mechanism": "",
                "outcome": "",
                "closed": "",
            },
        )

    for stamp, message in events:
        m = EVALUATES.search(message)
        if m:
            req = engine(int(m["engine"]))
            req["client"] = m["path"]
            req["pid"] = int(m["pid"])
            req["rights"] = _RIGHT.findall(m["rights"])
            req["started"] = stamp
            continue
        m = MECHANISM.search(message)
        if m:
            req = engine(int(m["engine"]))
            if m["mechanism"].startswith("builtin:authenticate") or m[
                "mechanism"
            ].startswith("builtin:reset-password"):
                req["prompted"] = req["prompted"] or stamp
            req["mechanism"] = m["mechanism"]
            continue
        m = OUTCOME.search(message)
        tail = ENGINE_AT_END.search(message)
        if m and tail:
            req = engine(int(tail["engine"]))
            if not req["client"]:
                req["client"], req["pid"] = m["client"], int(m["pid"])
            if m["right"] not in req["rights"]:
                req["rights"].append(m["right"])
            req["outcome"] = m["outcome"]
            req["closed"] = stamp
    return by_engine


def open_prompts(events):
    """Requests whose prompt is up and not yet answered, newest first."""
    reqs = [r for r in requests(events).values() if r["prompted"] and not r["outcome"]]
    return sorted(reqs, key=lambda r: r["prompted"], reverse=True)


class LogReader:
    """Runs one `log show` at a time as a child process; tick() never blocks.

    `log show` takes about two seconds, too long for Talon's main thread."""

    def __init__(
        self, seconds=300, popen=subprocess.Popen, clock=time.monotonic, timeout=20.0
    ):
        self.seconds = seconds
        self._popen = popen
        self._clock = clock
        self.timeout = timeout
        self.current = None  # (proc, out_path, started)
        self._killed = []  # timed-out reads whose exit is not read yet

    @property
    def busy(self):
        return self.current is not None

    def start(self):
        if self.current:
            return
        fd, out_path = tempfile.mkstemp(prefix="talon-authd-", suffix=".ndjson")
        os.close(fd)
        try:
            with open(out_path, "w") as out:
                proc = self._popen(
                    log_show_argv(self.seconds),
                    stdout=out,
                    stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL,
                )
        except Exception as e:
            _unlink(out_path)
            print(f"[sudo_prompt] could not start log show: {e}")
            return
        self.current = (proc, out_path, self._clock())

    def tick(self):
        """Events when the read finished, else None."""
        self._killed = [p for p in self._killed if p.poll() is None]
        if not self.current:
            return None
        proc, out_path, started = self.current
        try:
            if proc.poll() is None:
                if self._clock() - started > self.timeout:
                    # A Popen freed before its exit is read logs a ResourceWarning.
                    self._killed.append(proc)
                    self.current = None
                    proc.kill()
                    _unlink(out_path)
                return None
            self.current = None
            with open(out_path, errors="replace") as f:
                events = parse_ndjson(f)
            _unlink(out_path)
            return events
        except Exception as e:
            self.current = None
            _unlink(out_path)
            print(f"[sudo_prompt] log show read failed: {e}")
            return None


def _unlink(path):
    with contextlib.suppress(OSError):
        os.unlink(path)
