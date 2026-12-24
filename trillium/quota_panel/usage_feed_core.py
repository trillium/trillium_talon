"""Shared usage-feed reader core: read-only cache of the fm_quota hub. No talon import.

ONE machine (the MacBook) queries the vendors and publishes into the hub; every other
reader, including this Talon code, only reads the hub's cache with plain HTTP GETs. Nothing
here runs a subprocess, runs quota-axi, reads credentials or contacts a vendor.

GET <base>  returns {source: {source, receivedAt, from{...}, report{...}}} for all sources.
A reading is stale when the publisher's receivedAt is older than stale_after seconds; the
last good reading is always kept and keeps being served (marked stale), and a hub that is
down only flips `ok` to False.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

DEFAULT_BASE = "http://100.84.99.99:8794/fm_quota"
DEFAULT_SOURCES = "mini0,melanie"
DEFAULT_STALE_AFTER = 300.0
HTTP_TIMEOUT = 5.0


def source_url(base: str, source: str) -> str:
    """URL for one source: keys with '@' or dots (e.g. mbcurtin@gmail.com) are percent-encoded."""
    return f"{base.rstrip('/')}/{urllib.parse.quote(source, safe='')}"


def parse_sources(spec) -> list[str]:
    return [s.strip() for s in str(spec or "").split(",") if s.strip()]


def http_get_json(url: str, timeout: float = HTTP_TIMEOUT):
    """The only network call in the feed: GET the hub (never a vendor)."""
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def _epoch(iso) -> float | None:
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


class Snapshot:
    __slots__ = ("source", "report", "received_at", "age", "stale", "ok")

    def __init__(self, source, report, received_at, age, stale, ok):
        self.source, self.report, self.received_at = source, report, received_at
        self.age, self.stale, self.ok = age, stale, ok


class Feed:
    def __init__(self, base_fn, sources_fn, stale_fn=None, fetch=http_get_json, clock=time.time):
        self._base, self._sources = base_fn, sources_fn
        self._stale_after = stale_fn or (lambda: DEFAULT_STALE_AFTER)
        self._fetch, self._clock = fetch, clock
        self._lock = threading.Lock()
        self._entries: dict[str, dict] = {}   # source -> {report, received_at}
        self.last_ok = 0.0                     # epoch of the last good hub read
        self.last_error: str | None = None

    @property
    def ok(self) -> bool:
        return self.last_error is None and self.last_ok > 0

    def refresh(self) -> bool:
        """One blocking read of the hub (call from a worker thread). Keeps the last good
        data on any failure. Returns True on success."""
        try:
            data = self._fetch(self._base())
            if not isinstance(data, dict):
                raise ValueError("hub reply is not a JSON object")
        except Exception as e:
            with self._lock:
                self.last_error = f"{type(e).__name__}: {e}"
            return False
        with self._lock:
            for src, item in data.items():
                if not (isinstance(item, dict) and isinstance(item.get("report"), dict)):
                    continue
                entry = {
                    "report": item["report"],
                    "received_at": _epoch(item.get("receivedAt"))
                    or _epoch(item["report"].get("generatedAt")),
                }
                # A source is known by its key and by the name it was posted as (the hub's
                # own `postedAs` field); when two keys claim one name the freshest wins.
                for name in {src, item.get("postedAs")} - {None, ""}:
                    old = self._entries.get(name)
                    if old is None or name == src and not self._claimed(name, data) or \
                            (entry["received_at"] or 0) >= (old["received_at"] or 0):
                        self._entries[name] = entry
            self.last_ok, self.last_error = self._clock(), None
        return True

    @staticmethod
    def _claimed(name, data) -> bool:
        """True if some other hub key says it was posted as `name`."""
        return any(isinstance(v, dict) and k != name and v.get("postedAs") == name
                   for k, v in data.items())

    def snapshot(self, source: str) -> Snapshot | None:
        """Cached reading for `source`, or None if the hub never had it."""
        with self._lock:
            entry = self._entries.get(source)
            ok = self.last_error is None and self.last_ok > 0
        if entry is None:
            return None
        rec = entry["received_at"]
        age = max(0.0, self._clock() - rec) if rec else None
        stale = age is None or age > self._stale_after()
        return Snapshot(source, entry["report"], rec, age, stale, ok)

    def sources(self) -> list[str]:
        return parse_sources(self._sources())


def claude_usage(report) -> dict | None:
    """Claude windows from a quota-axi report as utilization (100 - percentRemaining):
    {"five_hour": {"util", "resets_at"}, "seven_day": {...}} or None if absent."""
    if not isinstance(report, dict):
        return None
    for p in report.get("providers") or []:
        if isinstance(p, dict) and p.get("provider") == "claude":
            out = {}
            for w in p.get("windows") or []:
                wid, rem = w.get("id") or w.get("name"), w.get("percentRemaining")
                if wid in ("five_hour", "seven_day") and isinstance(rem, (int, float)):
                    out[wid] = {"util": 100 - rem, "resets_at": w.get("resetsAt")}
            return out if "seven_day" in out else (out or None)
    return None


def usage_text(report, now=None) -> str:
    """The indicator's usage text exactly as poll_usage.py made it: "<seven_day>%  <N>c"
    where Nc is how many 5-hour windows remain before the 7-day reset. "" if no data."""
    usage = claude_usage(report)
    if not usage or "seven_day" not in usage:
        return ""
    seven = round(usage["seven_day"]["util"])
    parts = [f"{seven}%"]
    reset = _epoch(usage["seven_day"].get("resets_at"))
    if reset is not None:
        secs = reset - (now if now is not None else time.time())
        parts.append("0c" if secs <= 0 else f"{int(secs / 3600 / 5)}c")
    return "  ".join(parts)
