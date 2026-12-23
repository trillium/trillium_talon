"""
Write ~/.talon/startup_status.json for each Talon boot from Talon's own end-of-startup summary.

Talon logs "[!] N error(s) during startup" only after every "ready" callback has returned, so a poll started when this
file loads reads talon.log until the boot's summary is there. It does not wait for "ready": a ready callback that
stalls before this file's would keep it from ever starting.
"""

import json
import re
from datetime import datetime
from pathlib import Path

from talon import app, cron

TALON_LOG = Path.home() / ".talon" / "talon.log"
STATUS_FILE = Path.home() / ".talon" / "startup_status.json"
STATUS_HISTORY_DIR = Path.home() / ".talon" / "startup_history"

POLL = "1s"
# A boot with no errors and no warnings may print no summary lines, so a boot is read this many polls after its launch
# line even without them.
SETTLE_POLLS = 3
# Public 0.4.0 boots whose user "ready" callback stalled never logged their launch line; such a boot is recorded
# unfinished after this many polls.
GIVE_UP_POLLS = 120
# talon.log reaches 100 MB, so only its end is read. A boot's lines up to its summary took about 260 KB on the beta and
# 240 KB on the public release (Dec 22, 2026).
TAIL_BYTES = 8 << 20

# The beta writes "DEBUG init: Talon Version", "ERROR init: [!] 6 error(s) during startup" and
# "ERROR debug: <module> (<file>) import failed". The public release (0.4.0) writes the same lines without "init: " and
# "debug: ", and "WARNING" where the beta writes "WARN". .scripts/talon_live_sync.py reads the same lines.
STAMP = re.compile(
    r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+) +([A-Z]+)(?: (?:(?:init|debug): )?(.*))?$"
)
BANNER = re.compile(
    rb"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+ +DEBUG (?:init: )?Talon Version: "
)
LAUNCHED = re.compile(r"Dispatched launch events")
SUMMARY = re.compile(r"\[!\] (\d+) (error|warning)\(s\) during startup")
SUMMARY_END = re.compile(r"Startup warnings displayed at")
IMPORT_FAILED = re.compile(r"(\S+) \((.+)\) import failed$")
PARSE_FAILED = re.compile(r'Failed to parse \w+ in "([^"]+)"')
CALLBACK = re.compile(r'cb error topic="([^"]+)" cb=(\S+)')
PY_WARNING = re.compile(r"(?:_py_warnings: )?(\S+?):(\d+): (\w+Warning): (.*)")
# An exception line starts at column 0 with its dotted class name; frames, carets and message continuations are indented.
EXCEPTION = re.compile(r"^[A-Za-z_][\w.]*(?::|$)")


def boot_text(log: Path) -> str | None:
    """talon.log from the last boot's 'Talon Version' line on, or None when its end holds no boot line."""
    if not log.exists():
        return None
    with open(log, "rb") as f:
        size = f.seek(0, 2)
        f.seek(max(0, size - TAIL_BYTES))
        data = f.read()
    # A regex over 8 MB took 100-200 ms a poll; rfind finds the candidates in under 1 ms.
    end = len(data)
    while (i := data.rfind(b"Talon Version: ", 0, end)) >= 0:
        start = data.rfind(b"\n", 0, i) + 1
        if BANNER.match(data, start):
            return data[start:].decode("utf-8", "replace")
        end = i
    return None


def _entries(lines):
    """Log entries: each stamped line with the unstamped lines under it (stack frames, the exception)."""
    entry = None
    for line in lines:
        m = STAMP.match(line)
        if m:
            if entry:
                yield entry
            entry = (m.group(2), m.group(3) or "", [])
        elif entry:
            entry[2].append(line)
    if entry:
        yield entry


def _exception(rest: list[str]) -> str | None:
    return next((line.rstrip() for line in rest if EXCEPTION.match(line)), None)


def _error(message: str, rest: list[str]) -> dict:
    exception = _exception(rest)
    if m := IMPORT_FAILED.match(message):
        return {
            "type": "import",
            "module": m.group(1),
            "file": m.group(2),
            "message": exception or message,
        }
    if m := PARSE_FAILED.match(message):
        return {"type": "parse", "file": m.group(1), "message": message}
    if m := CALLBACK.match(message):
        return {
            "type": "callback",
            "topic": m.group(1),
            "callback": m.group(2),
            "message": exception or message,
        }
    return {"type": "error", "message": exception or message.strip()}


def _warning(message: str) -> dict:
    if m := PY_WARNING.match(message):
        return {
            "type": m.group(3),
            "file": m.group(1),
            "line": int(m.group(2)),
            "message": m.group(4).strip(),
        }
    return {"type": "talon", "message": message.strip()}


def read_boot(text: str) -> dict:
    """Read one boot's log text, which starts at its 'Talon Version' line.

    Talon's errors are the ERROR entries before its first summary line. Right after "[!] N warning(s)" Talon logs again
    each warning it counted, so the warnings are read there; the public release logs none of them earlier.
    """
    lines = text.splitlines()
    boot = {
        "started": STAMP.match(lines[0]).group(1),
        "launched": False,
        "summarized": False,
        "error_count": None,
        "warning_count": None,
        "errors": [],
        "warnings": [],
    }
    section = "loading"
    for level, message, rest in _entries(lines[1:]):
        if SUMMARY_END.match(message):
            boot["summarized"] = True
            break
        if m := SUMMARY.match(message):
            boot[f"{m.group(2)}_count"] = int(m.group(1))
            section = "warnings" if m.group(2) == "warning" else "done"
        elif LAUNCHED.match(message):
            boot["launched"] = True
        elif section == "loading" and level == "ERROR":
            boot["errors"].append(_error(message, rest))
        elif section == "warnings" and level.startswith("WARN"):
            boot["warnings"].append(_warning(message))
    return boot


def status_of(boot: dict) -> dict:
    """The status file for a boot: Talon's own counts, or the ERROR entries so far for a boot that never launched."""
    finished = boot["launched"]
    error_count = boot["error_count"]
    if error_count is None:
        error_count = len(boot["errors"])
    warning_count = boot["warning_count"]
    if warning_count is None and finished:
        warning_count = 0
    return {
        "timestamp": datetime.now().isoformat(),
        "boot_started": boot["started"],
        "finished": finished,
        "error_count": error_count,
        "warning_count": warning_count,
        "errors": boot["errors"],
        "warnings": boot["warnings"],
        "success": finished and error_count == 0,
    }


def write_status(status: dict):
    STATUS_FILE.write_text(json.dumps(status, indent=2))

    STATUS_HISTORY_DIR.mkdir(exist_ok=True)
    history_file = (
        STATUS_HISTORY_DIR / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    )
    history_file.write_text(json.dumps(status, indent=2))
    for old_file in sorted(STATUS_HISTORY_DIR.glob("*.json"), reverse=True)[20:]:
        old_file.unlink()

    if status["success"]:
        return
    if status["finished"]:
        title = f"Startup: {status['error_count']} error(s), {status['warning_count']} warning(s)"
    else:
        title = f"Startup did not finish: {status['error_count']} error(s) so far"
    app.notify(title, "See ~/.talon/startup_status.json for details")


class _Watch:
    """Polls talon.log until the boot has printed its summary."""

    def __init__(self):
        self.job = None
        self.polls = 0
        self.launched_polls = 0

    def start(self):
        self.stop()
        self.polls = self.launched_polls = 0
        self.job = cron.interval(POLL, self.poll)

    def stop(self):
        if self.job is not None:
            cron.cancel(self.job)
            self.job = None

    def poll(self):
        # An exception would leave the interval failing every second; stop first and let Talon log it.
        try:
            self.step()
        except Exception:
            self.stop()
            raise

    def step(self):
        self.polls += 1
        text = boot_text(TALON_LOG)
        if text is None:
            self.stop()
            print(
                f"startup_status: no 'Talon Version' line in the last {TAIL_BYTES >> 20} MB of {TALON_LOG}"
            )
            return
        boot = read_boot(text)
        if boot["launched"]:
            self.launched_polls += 1
        if (
            boot["summarized"]
            or self.launched_polls >= SETTLE_POLLS
            or self.polls >= GIVE_UP_POLLS
        ):
            self.stop()
            write_status(status_of(boot))


watch = _Watch()
watch.start()
