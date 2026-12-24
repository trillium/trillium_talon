"""Talon wiring for the shared usage feed (see usage_feed_core.py).

One Feed instance shared by the quota panel and the mode indicator's usage text.
Settings: usage_feed_base_url, usage_feed_sources (ordered; first = this user's own
account), usage_feed_stale_seconds, usage_feed_interval. Reads only the hub's cache.
"""

import threading
import time

from talon import Module, cron, settings

from . import usage_feed_core as core

mod = Module()
mod.setting("usage_feed_base_url", type=str, default=core.DEFAULT_BASE,
            desc="fm_quota hub base URL (read only cache of one computer's vendor queries)")
mod.setting("usage_feed_sources", type=str, default=core.DEFAULT_SOURCES,
            desc="Comma list of hub sources, in order; the first is this user's own account")
mod.setting("usage_feed_stale_seconds", type=int, default=300,
            desc="A hub reading older than this is shown dimmed/stale (last good value kept)")
mod.setting("usage_feed_interval", type=int, default=60,
            desc="Seconds between hub reads (minimum 15)")


def _get(name, fallback):
    try:
        v = settings.get(name)
        return fallback if v is None else v
    except Exception:
        return fallback


feed = core.Feed(
    base_fn=lambda: str(_get("user.usage_feed_base_url", core.DEFAULT_BASE)).rstrip("/"),
    sources_fn=lambda: _get("user.usage_feed_sources", core.DEFAULT_SOURCES),
    stale_fn=lambda: float(_get("user.usage_feed_stale_seconds", 300)),
)
_busy = threading.Event()
_last_start = 0.0
listeners = []  # callables run on the main thread after each finished read


def _refresh_thread():
    try:
        feed.refresh()
    finally:
        _busy.clear()
        cron.after("0ms", _notify)


def _notify():
    for fn in list(listeners):
        try:
            fn()
        except Exception as e:
            print(f"[usage_feed] listener failed: {e}")


def _tick():
    """Cron (5s): start one background hub read when due. Never blocks, no subprocess."""
    global _last_start
    interval = max(15, int(_get("user.usage_feed_interval", 60)))
    if _busy.is_set() or time.time() - _last_start < interval:
        return
    _busy.set()
    _last_start = time.time()
    threading.Thread(target=_refresh_thread, name="usage_feed", daemon=True).start()


def refresh_now():
    global _last_start
    _last_start = 0.0


cron.interval("5s", _tick)
