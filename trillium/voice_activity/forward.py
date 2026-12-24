"""Sends the voice activity tail to the fleet OpenTelemetry listener as OTLP JSON log records.

Standard library only and no Talon imports: Talon starts this file as a child process
(`voice_forward.py`) and the tests run it directly. The local tail stays the source; this
only reads it. The saved offset moves past a line once the listener took it, so a listener
that is down or refusing holds every event and gets them all, once and in order, on return.

The bearer token is read from a file on each pass and goes only into the request header.
Nothing here prints it, a URL or a response body.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

try:
    from . import tail
except ImportError:  # started as a script by path
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import tail

DEFAULT_URL = "http://ultra:4318/v1/logs"
DEFAULT_TOKEN_FILE = Path.home() / ".config" / "otel-listener" / "sender.token"
STATE_NAME = "forward.json"
INTERVAL = 10.0
MAX_BACKOFF = 300.0
BATCH_LINES = 200
REQUEST_TIMEOUT = 10.0
# Day files this far back are still read for lines that landed late.
MAX_DAYS_BEHIND = 14
SERVICE = "trillium-talon-voice"

HELD, SENT, REFUSED = "held", "sent", "refused"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the bearer header to whatever host it names."""

    def redirect_request(self, *args, **kwargs):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def _attribute(key: str, value) -> dict:
    if isinstance(value, bool):
        wrapped = {"boolValue": value}
    elif isinstance(value, int):
        wrapped = {
            "intValue": str(value)
        }  # OTLP JSON writes 64-bit integers as strings
    else:
        wrapped = {"stringValue": str(value)}
    return {"key": key, "value": wrapped}


def log_record(line: dict) -> dict | None:
    """One tail line as an OTLP log record, or None when it is not a tail event."""
    kind = line.get("kind")
    if kind not in tail.FIELDS or not isinstance(line.get("mac"), str):
        return None
    try:
        when_ns = round(datetime.fromisoformat(line["ts"]).timestamp() * 1e9)
    except (KeyError, TypeError, ValueError):
        return None
    # The tail's own field list again: this is the last place text could slip out.
    attributes = [
        _attribute("voice.kind", kind),
        _attribute("voice.origin", line.get("origin", "")),
    ]
    attributes += [
        _attribute(f"voice.{name}", line[name])
        for name in tail.FIELDS[kind]
        if name in line
    ]
    return {
        "timeUnixNano": str(when_ns),
        "severityNumber": 9,
        "severityText": "INFO",
        "body": {"stringValue": f"voice.{kind}"},
        "attributes": attributes,
    }


def payload(lines: list[dict]) -> dict:
    """The request body: one resource per Mac so `host.name` is the Mac that spoke."""
    by_mac: dict[str, list[dict]] = {}
    for line in lines:
        record = log_record(line)
        if record:
            by_mac.setdefault(line["mac"], []).append(record)
    return {
        "resourceLogs": [
            {
                "resource": {
                    "attributes": [
                        _attribute("host.name", mac),
                        _attribute("service.name", SERVICE),
                    ]
                },
                "scopeLogs": [
                    {"scope": {"name": "voice-activity"}, "logRecords": records}
                ],
            }
            for mac, records in by_mac.items()
        ]
    }


def read_token(path) -> str | None:
    try:
        token = Path(path).expanduser().read_text().strip()
    except OSError:
        return None
    # One printable word: anything else in the file is a mistake, not a token.
    if not token or not token.isprintable() or " " in token:
        return None
    return token


def post(url: str, token: str, body: dict) -> str:
    """HELD when the listener could not take it now, REFUSED when it never will, else SENT."""
    request = urllib.request.Request(
        url,
        data=json.dumps(body, separators=(",", ":")).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        },
        method="POST",
    )
    try:
        with _opener.open(request, timeout=REQUEST_TIMEOUT) as reply:
            reply.read(1024)
            return SENT if 200 <= reply.status < 300 else HELD
    except urllib.error.HTTPError as ex:
        # 401/403 is a token that is not set up yet, which a person fixes: hold.
        return REFUSED if ex.code in (400, 413, 422) else HELD
    except (OSError, ValueError):
        return HELD


def _load(state_path: Path) -> dict[str, int] | None:
    """The saved offset of each day file, or None when nothing was saved yet."""
    try:
        saved = json.loads(state_path.read_text())["days"]
        return {str(day): max(0, int(offset)) for day, offset in saved.items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _save(state_path: Path, offsets: dict[str, int]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    scratch = state_path.with_suffix(".tmp")
    scratch.write_text(json.dumps({"days": offsets}))
    os.replace(scratch, state_path)


def _send_lines(url, token, lines) -> str:
    """Send `lines`; a batch the listener refuses is halved until one bad line is left."""
    body = payload([entry for _, entry in lines])
    if not body["resourceLogs"]:
        return SENT  # nothing sendable in these lines
    result = post(url, token, body)
    if result != REFUSED:
        return result
    if len(lines) == 1:
        return SENT  # this line can never be delivered; it must not block the rest
    middle = len(lines) // 2
    first = _send_lines(url, token, lines[:middle])
    return first if first != SENT else _send_lines(url, token, lines[middle:])


def _day_file(directory, day: date) -> Path:
    return tail.day_file(directory, datetime.combine(day, datetime.min.time()))


def forward_once(directory, state_path, url, token, today: date | None = None):
    """Send every complete new line of every recent day file.

    Returns (lines delivered, SENT or HELD). Each day file has its own offset because lines
    still land in an earlier day's file later: a Handy take is written at the take's own time,
    and `voice_stats.py add duet --at` names a time inside an ended session.
    """
    today = today or datetime.now().astimezone().date()
    state_path = Path(state_path)
    # Tomorrow too: after a move west the Mac's date can run behind a file it already wrote.
    days = [today + timedelta(days=n) for n in range(-MAX_DAYS_BEHIND, 2)]
    offsets = _load(state_path)
    if offsets is None:
        # First run: today's file from its start, earlier days are history that was never sent.
        offsets = {}
        for day in days:
            if day < today:
                with contextlib.suppress(OSError):
                    offsets[day.isoformat()] = _day_file(directory, day).stat().st_size
    delivered = 0
    for day in days:
        key = day.isoformat()
        offset = offsets.get(key, 0)
        data = b""
        with contextlib.suppress(OSError):
            path = _day_file(directory, day)
            size = path.stat().st_size
            if size < offset:
                offset = 0  # the file was replaced; start it again
            with open(path, "rb") as handle:
                handle.seek(offset)
                data = handle.read(size - offset)
        end = (
            data.rfind(b"\n") + 1
        )  # a line still being written is left for the next pass
        raw_lines = data[:end].splitlines(keepends=True)
        for start in range(0, len(raw_lines), BATCH_LINES):
            chunk = raw_lines[start : start + BATCH_LINES]
            parsed = []
            for raw in chunk:
                try:
                    entry = json.loads(raw)
                except ValueError:
                    continue  # a torn line costs one event
                if isinstance(entry, dict):
                    parsed.append((raw, entry))
            if _send_lines(url, token, parsed) != SENT:
                offsets[key] = offset
                _save(state_path, offsets)
                return delivered, HELD
            offset += sum(len(raw) for raw in chunk)
            delivered += len(parsed)
            offsets[key] = offset
            _save(state_path, offsets)
        if offset:
            offsets[key] = offset
    # Days that left the window need no offset.
    kept = {day.isoformat() for day in days}
    _save(state_path, {k: v for k, v in offsets.items() if k in kept})
    return delivered, SENT


def _say(message: str) -> None:
    print(f"[voice_forward] {message}", flush=True)


def run(args) -> int:
    directory = Path(args.dir)
    state_path = Path(args.state) if args.state else directory / STATE_NAME
    state_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Never closed: the flock lasts as long as this handle does, which is the process.
    lock = open(state_path.with_suffix(".lock"), "w")  # noqa: SIM115
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return 0  # another forwarder owns this state
    parent = os.getppid()
    wait, last_note = args.interval, None
    while True:
        token = read_token(args.token_file)
        if token is None:
            outcome, note = HELD, "no usable token file; holding events"
        else:
            try:
                delivered, outcome = forward_once(
                    directory, state_path, args.url, token
                )
                note = f"delivered {delivered} events" if delivered else None
                if outcome == HELD:
                    note = "listener not taking events; holding them"
            except Exception as ex:
                outcome, note = HELD, f"pass failed: {type(ex).__name__}"
        if note and note != last_note:
            _say(note)
        last_note = note if outcome == HELD else None
        wait = args.interval if outcome == SENT else min(MAX_BACKOFF, wait * 2)
        if args.once:
            return 0 if outcome == SENT else 1
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if os.getppid() != parent:
                return 0  # Talon ended; nothing else would stop this
            time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", default=str(tail.DEFAULT_DIR))
    parser.add_argument("--state", default="")
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--token-file", default=str(DEFAULT_TOKEN_FILE))
    parser.add_argument("--interval", type=float, default=INTERVAL)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args(argv)
    if not args.url.startswith(("http://", "https://")):
        _say("url must be http or https")
        return 2
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
