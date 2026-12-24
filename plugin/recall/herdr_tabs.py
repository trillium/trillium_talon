"""Herdr tab resolver: spoken tab label -> (workspace_id, tab_id) -> focus.

Pure Python, no talon import, so it unit-tests without the Talon runtime.

Facts (verified 2026-10-24): `herdr tab focus` takes an ID only; labels come
from `herdr tab list` (JSON {result:{tabs:[{label, tab_id, workspace_id, ...}]}});
tab `number` is NOT unique and labels can repeat, so duplicate labels refuse
to resolve rather than guess.

Nothing here raises. `get_tabs()` serves a TTL cache and only shells out on a
cache miss; call `refresh()` from a timer/thread, never from a draw path or a
Talon hot path (use `get_tabs(allow_fetch=False)` there).
"""

import json
import os
import re
import subprocess
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor, wait

HERDR = "herdr"
HOST_APP = "WezTerm"
CACHE_TTL = 10.0
TIMEOUT = 5

# Written every 10 s by the talon-poll launchd agent (docs/poll-agent.md); Talon
# reads it instead of starting `herdr tab list` itself.
FEED_PATH = os.path.join(
    os.environ.get("TALON_POLL_DIR", os.path.expanduser("~/.cache/talon-poll")),
    "herdr_tabs.json",
)
# A feed older than this means the agent is down; Talon then lists tabs itself.
FEED_MAX_AGE = 60.0

# Used when `herdr machine list` fails or lists nothing enabled.
FALLBACK_HOSTS = ["mini0", "mini1"]


def _machine_labels():
    """Labels (column 2) of every machine marked enabled in `herdr machine
    list` (tab-separated: id, label, target, session, state). `--machine`
    takes the label. Never raises; falls back to FALLBACK_HOSTS on failure or
    when no machine is enabled."""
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


# Remote hosts whose tabs join the spoken list: every enabled herdr machine,
# read at import (and every minute on Linux, see refresh_hosts).
HOSTS = _machine_labels()


def refresh_hosts():
    """Re-read `herdr machine list` and update HOSTS in place, so a machine saved or
    enabled after Talon started joins the spoken list (herdr_tab_voice_linux.py runs
    this every minute on Linux; macOS reads the list once at import). The pool stays
    the size HOSTS had at import, since a thread started later would belong to the
    cron tick that started it, so an added machine's leg can wait for a free worker."""
    labels = _machine_labels()
    if labels != HOSTS:
        HOSTS[:] = labels


# Spoken list skips transient worker tabs whose cleaned label starts with one
# of these; EXTRA_ALLOWED re-admits specific labels (e.g. "fm-advisor").
FM_PREFIXES = ("fm-",)
EXTRA_ALLOWED = []
# Consecutive failed refreshes before a host's stale cache is dropped.
MAX_MISSES = 3

_warned_no_feed = False
_cache = {}  # host-key -> {"at": float, "tabs": list}
_misses = {}  # host-key -> consecutive failed refreshes


def _start_pool(workers):
    """A pool whose threads all start now, while this module loads.

    One pool serves every refresh because Talon logs a stack-trace warning for
    every thread a user script starts, and a refresh runs every 10 s. A thread
    keeps the Talon resource context of the code that started it, so started
    lazily these would belong to whichever cron tick came first; started here
    they share this module's context, which goes only when the module reloads
    and makes a new pool. Each start task waits at the barrier, so every submit
    finds no idle thread and starts the next one."""
    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="herdr-tabs")
    gate = threading.Barrier(workers)
    for _ in range(workers):
        pool.submit(gate.wait, TIMEOUT)
    return pool


_pool = _start_pool(1 + len(HOSTS))
_legs = {}  # host-key -> Future of that host's latest refresh
_legs_lock = threading.Lock()


def herdr_cmd(args, host=None):
    """argv for a herdr call, local or `herdr --machine <label> ...` for a
    remote leg (`host` is a herdr machine label, not an ssh alias)."""
    return [HERDR, "--machine", host, *args] if host else [HERDR, *args]


def fetch_tabs(host=None):
    """One live `herdr tab list`. Returns a list of tab dicts, or None if
    herdr is unavailable / returns junk. Never raises."""
    try:
        out = subprocess.run(
            herdr_cmd(["tab", "list"], host),
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
        ).stdout
        tabs = json.loads(out).get("result", {}).get("tabs")
        if not isinstance(tabs, list):
            return None
        return [t for t in tabs if isinstance(t, dict)]
    except Exception as e:
        print(f"[herdr_tabs] tab list failed ({host or 'local'}): {e}")
        return None


def read_feed(path=None, now=time.time):
    """The agent's feed document, or None when it is missing, unreadable or
    older than FEED_MAX_AGE. Never raises."""
    try:
        with open(path or FEED_PATH) as f:
            doc = json.load(f)
        if now() - float(doc.get("updated", 0)) > FEED_MAX_AGE:
            return None
        return doc if isinstance(doc.get("hosts"), dict) else None
    except Exception:
        return None


def _feed_tabs(host, feed):
    """Tabs for `host` from the feed: a list when the agent's latest leg
    succeeded, None when it failed or the feed has no such host."""
    entry = feed.get("hosts", {}).get(host or "")
    if (
        isinstance(entry, dict)
        and entry.get("ok")
        and isinstance(entry.get("tabs"), list)
    ):
        return [t for t in entry["tabs"] if isinstance(t, dict)]
    return None


def refresh(host=None, feed=None):
    """Fill the cache for `host`: from `feed` when the agent's feed is fresh
    (no subprocess), else a live fetch. On failure the previous cache is kept.
    Returns the cached tabs."""
    key = host or ""
    tabs = _feed_tabs(host, feed) if feed is not None else fetch_tabs(host)
    if tabs is not None:
        _cache[key] = {"at": time.time(), "tabs": tabs}
        _misses[key] = 0
    else:
        _misses[key] = _misses.get(key, 0) + 1
        if _misses[key] >= MAX_MISSES:
            _cache.pop(key, None)
    return list(_cache.get(key, {}).get("tabs", []))


def get_tabs(host=None, allow_fetch=True):
    """Cached tabs; refresh when older than CACHE_TTL (unless allow_fetch is
    False, in which case this never runs a subprocess)."""
    entry = _cache.get(host or "")
    if entry and (time.time() - entry["at"] < CACHE_TTL or not allow_fetch):
        return list(entry["tabs"])
    if not allow_fetch:
        return []
    return refresh(host)


def clean_label(label):
    """Label text with emoji/symbols, variation selectors, ZWJ and surrounding
    whitespace removed ("💎💎 Fixer" -> "Fixer"). Matching and spoken forms use
    this text only."""
    kept = []
    # keycap emoji "0️⃣" is digit + optional FE0F + U+20E3: drop the digit too
    text = re.sub("[0-9#*]\ufe0f?\u20e3", "", str(label or ""))
    for ch in text:
        cat = unicodedata.category(ch)
        if cat[0] == "S" or cat in ("Cf", "Co", "Cs", "Cc"):
            continue
        if 0xFE00 <= ord(ch) <= 0xFE0F or 0xE0100 <= ord(ch) <= 0xE01EF:
            continue
        if cat == "Mn" and kept and unicodedata.category(kept[-1])[0] == "S":
            continue
        kept.append(ch)
    return " ".join("".join(kept).split())


def _norm(label):
    return clean_label(label).lower()


def label_index(tabs):
    """{normalised label: [tab, ...]} skipping empty labels."""
    index = {}
    for t in tabs or []:
        key = _norm(t.get("label"))
        if key:
            index.setdefault(key, []).append(t)
    return index


def unique_labels(tabs):
    """{normalised label: label as shown} for labels held by exactly one tab."""
    return {
        k: clean_label(v[0]["label"])
        for k, v in label_index(tabs).items()
        if len(v) == 1
    }


def resolve(label, host=None, allow_fetch=True):
    """Return (workspace_id, tab_id) for a unique, case-insensitive label match,
    else None (missing, duplicate, empty, herdr down). Never raises."""
    try:
        matches = label_index(get_tabs(host, allow_fetch)).get(_norm(label), [])
        if len(matches) != 1:
            if len(matches) > 1:
                print(f"[herdr_tabs] ambiguous label {label!r}: {len(matches)} tabs")
            return None
        tab = matches[0]
        ws, tid = tab.get("workspace_id"), tab.get("tab_id")
        return (ws, tid) if tid else None
    except Exception as e:
        print(f"[herdr_tabs] resolve failed: {e}")
        return None


def focus_commands(workspace_id, tab_id, host=None):
    """argv list for: workspace focus, tab focus, bring the host app forward."""
    cmds = []
    if workspace_id:
        cmds.append(herdr_cmd(["workspace", "focus", workspace_id], host))
    cmds.append(herdr_cmd(["tab", "focus", tab_id], host))
    cmds.append(["open", "-a", HOST_APP])
    return cmds


def focus_tab(label, host=None):
    """Focus the tab labelled `label` and bring WezTerm forward. Returns True
    if the focus commands ran. Never raises."""
    try:
        target = resolve(label, host)
        if not target:
            return False
        for argv in focus_commands(*target, host=host):
            subprocess.run(argv, check=False, timeout=TIMEOUT, capture_output=True)
        return True
    except Exception as e:
        print(f"[herdr_tabs] focus {label!r} failed: {e}")
        return False


# --- multi-host: local + HOSTS merged, labels unique across all of them ---


def start_refresh(hosts=None):
    """Fill the caches from the agent's feed when it is fresh. Otherwise start
    refreshing local + every host on the shared pool and return at once with
    their futures. A host whose previous refresh is still running is not
    asked again, so an unreachable one (TIMEOUT seconds a try) never queues
    behind itself or holds a worker the other hosts need."""
    legs = [None, *(HOSTS if hosts is None else hosts)]
    feed = read_feed()
    if feed is not None:
        # A file read, so it runs here and not on the pool.
        for host in legs:
            refresh(host, feed=feed)
        return []
    global _warned_no_feed
    if not _warned_no_feed:
        _warned_no_feed = True
        print("[herdr_tabs] no fresh talon-poll feed; listing tabs from Talon")
    with _legs_lock:
        for host in legs:
            leg = _legs.get(host or "")
            if leg is None or leg.done():
                _legs[host or ""] = _pool.submit(refresh, host)
        return [_legs[host or ""] for host in legs]


def refresh_all(hosts=None):
    """Refresh local + every host in parallel and wait for them (bounded by
    TIMEOUT; unreachable hosts just count a miss). Returns merge_tabs() of the
    caches."""
    hosts = list(HOSTS if hosts is None else hosts)
    wait(start_refresh(hosts))
    return merge_tabs(hosts)


def merge_tabs(hosts=None):
    """[(host-or-None, tab)] from the caches only; never runs a subprocess."""
    hosts = list(HOSTS if hosts is None else hosts)
    return [(h, t) for h in [None, *hosts] for t in get_tabs(h, allow_fetch=False)]


def unique_labels_all(merged):
    """{normalised label: label as shown} for labels held by exactly one tab
    across ALL hosts."""
    return unique_labels([t for _, t in merged])


def voice_labels(merged):
    """unique_labels_all minus FM_PREFIXES labels (unless in EXTRA_ALLOWED)."""
    allowed = {_norm(x) for x in EXTRA_ALLOWED}
    return {
        k: v
        for k, v in unique_labels_all(merged).items()
        if k in allowed or not k.startswith(tuple(p.lower() for p in FM_PREFIXES))
    }


def resolve_any(label, hosts=None):
    """(host, workspace_id, tab_id) for a label unique across every host,
    from cache only, else None. Never raises."""
    try:
        merged = merge_tabs(hosts)
        matches = [(h, t) for h, t in merged if _norm(t.get("label")) == _norm(label)]
        if len(matches) != 1 or not _norm(label):
            if len(matches) > 1:
                print(f"[herdr_tabs] ambiguous label {label!r}: {len(matches)} tabs")
            return None
        host, tab = matches[0]
        tid = tab.get("tab_id")
        return (host, tab.get("workspace_id"), tid) if tid else None
    except Exception as e:
        print(f"[herdr_tabs] resolve_any failed: {e}")
        return None


def focus_any(label, hosts=None):
    """Focus a label unique across local + HOSTS, routing to its host. Cache
    only for resolution (no ssh on the voice path); the focus legs run ssh."""
    try:
        target = resolve_any(label, hosts)
        if not target:
            return False
        host, ws, tid = target
        for argv in focus_commands(ws, tid, host=host):
            subprocess.run(argv, check=False, timeout=TIMEOUT, capture_output=True)
        return True
    except Exception as e:
        print(f"[herdr_tabs] focus {label!r} failed: {e}")
        return False


# --- local next/previous tab: always the MacBook's Herdr, never ssh ---


def adjacent_tab_id(tabs, step):
    """tab_id of the tab `step` places from the focused tab, within the SAME
    workspace, wrapping at the ends; None if there is no focused tab, no id,
    or nothing to move to.

    Order is the order `herdr tab list` returns within the workspace: that is
    the visual tab order (`number` is a global creation counter, not a
    position). Pure: never raises."""
    try:
        tabs = [t for t in tabs or [] if isinstance(t, dict)]
        focused = next((t for t in tabs if t.get("focused") is True), None)
        if not focused:
            return None
        ws = focused.get("workspace_id")
        group = [t for t in tabs if t.get("workspace_id") == ws and t.get("tab_id")]
        ids = [t["tab_id"] for t in group]
        if focused.get("tab_id") not in ids or len(ids) < 2:
            return None
        return ids[(ids.index(focused["tab_id"]) + step) % len(ids)]
    except Exception:
        return None


def step_local_tab(step):
    """Focus the next (+1) / previous (-1) tab of THIS machine's Herdr. One
    local `herdr tab list`, one local `herdr tab focus`; no ssh, no keystrokes.
    Returns True if a focus ran. Never raises."""
    try:
        target = adjacent_tab_id(fetch_tabs(), step)
        if not target:
            return False
        subprocess.run(
            herdr_cmd(["tab", "focus", target]),
            check=False,
            timeout=TIMEOUT,
            capture_output=True,
        )
        return True
    except Exception as e:
        print(f"[herdr_tabs] step {step} failed: {e}")
        return False


# --- remote tabs: the client's selected machine is UI-only state ---
# Herdr has no CLI/API to retarget the attached client (`--machine` only talks to
# that machine's own server). The one way to switch the client onto a remote's
# tab is its Goto picker: prefix+g, "/" to search, Enter on the match.

PREFIX_KEY = "ctrl-b"
GOTO_KEY = "g"


def picker_query(label, hosts=None):
    """Text typed into the Goto picker's search for the tab spoken as `label`.

    The picker matches a query against machine names, workspace names and
    terminal rows, and a machine/workspace hit pulls in every terminal under it
    (verified in a Herdr lab, 0.9.5): "zephyr" matches the machine
    "mini0-zephyr", so Enter lands on that machine's first terminal instead of
    the Zephyr tab. The tab's raw label keeps its emoji ("💎0️⃣ Zephyr"), which
    machine and workspace names never contain, so only that tab's rows match.
    Falls back to the cleaned label when the tab is not in the cache. Cache
    only; never runs a subprocess."""
    try:
        matches = [
            t for _, t in merge_tabs(hosts) if _norm(t.get("label")) == _norm(label)
        ]
        if len(matches) == 1:
            raw = " ".join(str(matches[0].get("label") or "").split())
            if raw:
                return raw
    except Exception as e:
        print(f"[herdr_tabs] picker_query failed: {e}")
    return clean_label(label)


def goto_steps(label, hosts=None):
    """Ordered key steps that drive the Goto picker to `label`:
    [("key", "ctrl-b"), ("key", "g"), ("key", "/"), ("insert", "💎0️⃣ Zephyr"), ("key", "enter")].
    """
    return [
        ("key", PREFIX_KEY),
        ("key", GOTO_KEY),
        ("key", "/"),
        ("insert", picker_query(label, hosts)),
        ("key", "enter"),
    ]


def remote_target(label, hosts=None):
    """host name when `label` resolves to a tab on a remote host, else None."""
    target = resolve_any(label, hosts)
    return target[0] if target and target[0] else None
