#!/usr/bin/env python3
"""Always-on poller that keeps Talon from starting herdr, security or curl
processes on timers.

Every HERDR_INTERVAL seconds it runs `herdr [--machine <label>] tab list` for
this Mac and each enabled herdr machine; every TWITCH_INTERVAL seconds it asks
Twitch Helix whether the channel is live (urllib, no curl). Results go to JSON
under ~/.cache/talon-poll/, written atomically, for Talon to read. Install and
state: docs/poll-agent.md. Standard library only.
"""

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERDR = os.environ.get("HERDR_BIN", "/opt/homebrew/bin/herdr")
OUT_DIR = Path(os.environ.get("TALON_POLL_DIR", Path.home() / ".cache" / "talon-poll"))
HERDR_FILE = "herdr_tabs.json"
TWITCH_FILE = "twitch_status.json"
HERDR_INTERVAL = 10.0
TWITCH_INTERVAL = 30.0
MACHINE_LIST_INTERVAL = 60.0
TIMEOUT = 5
FALLBACK_HOSTS = ["mini0", "mini1"]
HELIX = "https://api.twitch.tv/helix/streams?user_login="
# After a Twitch auth failure the agent waits this long before trying the
# Keychain again, so a revoked token costs one lookup a few minutes, not 30 s.
AUTH_BACKOFF = 300.0


def atomic_write(path, data):
    """Write JSON so a reader never sees half a file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=1))
    os.replace(tmp, path)


def machine_labels():
    """Labels of every enabled herdr machine (column 2 of `herdr machine
    list`), or FALLBACK_HOSTS when the call fails or lists none."""
    try:
        out = subprocess.run(
            [HERDR, "machine", "list"], capture_output=True, text=True, timeout=TIMEOUT
        ).stdout
        labels = []
        for line in out.splitlines():
            cols = line.split("\t")
            if len(cols) >= 5 and cols[4].strip() == "enabled" and cols[1].strip():
                labels.append(cols[1].strip())
        return labels or list(FALLBACK_HOSTS)
    except Exception:
        return list(FALLBACK_HOSTS)


def fetch_tabs(host):
    """One `herdr tab list` for `host` (None = this Mac). List of tab dicts, or
    None when herdr is down or answers junk."""
    argv = [HERDR, "--machine", host, "tab", "list"] if host else [HERDR, "tab", "list"]
    try:
        out = subprocess.run(
            argv, capture_output=True, text=True, timeout=TIMEOUT
        ).stdout
        tabs = json.loads(out).get("result", {}).get("tabs")
        if not isinstance(tabs, list):
            return None
        return [t for t in tabs if isinstance(t, dict)]
    except Exception:
        return None


def build_herdr_feed(hosts, previous, fetch=fetch_tabs, now=time.time):
    """Feed document for local ("") plus `hosts`. A leg that fails keeps its
    last good tabs with ok=false, so Talon counts misses as it did when it
    polled itself instead of losing a host on one slow answer."""
    legs = ["", *hosts]
    with ThreadPoolExecutor(max_workers=len(legs)) as pool:
        results = list(pool.map(lambda h: fetch(h or None), legs))
    stamp = now()
    entries = {}
    for i, leg in enumerate(legs):
        tabs = results[i]
        old = (previous or {}).get("hosts", {}).get(leg, {})
        if tabs is not None:
            entries[leg] = {"ok": True, "at": stamp, "tabs": tabs}
        else:
            entries[leg] = {
                "ok": False,
                "at": old.get("at", 0),
                "tabs": old.get("tabs", []),
            }
    return {"updated": stamp, "machines": list(hosts), "hosts": entries}


def keychain_get(service):
    from twitch_auth import keychain_get as get

    return get(service)


def helix_request(url, client_id, bearer):
    """(status code, parsed JSON or {}) from one Helix GET."""
    req = urllib.request.Request(
        url, headers={"Authorization": f"Bearer {bearer}", "Client-Id": client_id}
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, {}
    except Exception:
        return 0, {}


class Twitch:
    """Stream status with credentials read from the Keychain once: the client
    id at first use, the bearer token at first use and again only after a 401."""

    def __init__(self, channel, request=helix_request, get=keychain_get):
        self.channel, self.request, self.get = channel, request, get
        self.client_id = ""
        self.bearer = ""
        self.retry_at = 0.0
        self.retry_error = ""

    def _load(self, refresh=False):
        self.client_id = self.client_id or self.get("twitch_client_id")
        if refresh:
            from twitch_auth import refresh_oauth_token

            token = refresh_oauth_token()
        else:
            token = self.get("twitch_oauth_token")
        self.bearer = token.removeprefix("oauth:")

    def _back_off(self, doc, error):
        """Stop asking the Keychain and Helix for AUTH_BACKOFF. Polls in that
        window repeat `error`, so the file says why Twitch is off rather than
        only that it is waiting."""
        self.retry_at = doc["updated"] + AUTH_BACKOFF
        self.retry_error = doc["error"] = error
        return doc

    def poll(self, now=time.time):
        stamp = now()
        doc = {"updated": stamp, "channel": self.channel, "ok": False, "live": False}
        if not self.channel:
            doc["error"] = "no channel"
            return doc
        if stamp < self.retry_at:
            doc["error"] = self.retry_error
            return doc
        try:
            if not (self.client_id and self.bearer):
                self._load()
            if not (self.client_id and self.bearer):
                return self._back_off(doc, "no credentials")
            url = HELIX + self.channel
            code, data = self.request(url, self.client_id, self.bearer)
            if code == 401:
                self._load(refresh=True)
                code, data = self.request(url, self.client_id, self.bearer)
            if code == 401:
                self.bearer = ""
                return self._back_off(doc, "unauthorized")
            if code != 200:
                doc["error"] = f"http {code}"
                return doc
        except Exception as e:
            doc["error"] = f"{type(e).__name__}"
            return doc
        doc["ok"] = True
        streams = data.get("data") or []
        if streams:
            s = streams[0]
            doc.update(
                live=True,
                viewers=s.get("viewer_count", 0),
                title=s.get("title", ""),
                game=s.get("game_name", ""),
                started_at=s.get("started_at", ""),
            )
        return doc


def read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except Exception:
        return {}


def run(channel, once=False):
    twitch = Twitch(channel)
    hosts, hosts_at = [], 0.0
    next_herdr = next_twitch = time.monotonic()
    while True:
        t = time.monotonic()
        if t >= next_herdr:
            if t - hosts_at >= MACHINE_LIST_INTERVAL or not hosts:
                hosts, hosts_at = machine_labels(), t
            feed = build_herdr_feed(hosts, read_json(OUT_DIR / HERDR_FILE))
            atomic_write(OUT_DIR / HERDR_FILE, feed)
            next_herdr = t + HERDR_INTERVAL
        if t >= next_twitch:
            atomic_write(OUT_DIR / TWITCH_FILE, twitch.poll())
            next_twitch = t + TWITCH_INTERVAL
        if once:
            return
        time.sleep(max(0.2, min(next_herdr, next_twitch) - time.monotonic()))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--twitch-channel", default=os.environ.get("TWITCH_CHANNEL", ""))
    p.add_argument("--once", action="store_true", help="one pass, then exit")
    args = p.parse_args(argv)
    run(args.twitch_channel, once=args.once)


if __name__ == "__main__":
    sys.exit(main())
