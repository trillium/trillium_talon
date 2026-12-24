"""Twitch status feed reader: fresh, stale, wrong channel, failed poll.
Source: task "move herdr tab and twitch polls out of Talon" (docs/poll-agent.md)."""

import importlib.util
import json
from datetime import UTC, datetime
from pathlib import Path

_PATH = (
    Path(__file__).resolve().parent.parent
    / "trillium"
    / "plugin"
    / "twitch"
    / "twitch_feed.py"
)
_spec = importlib.util.spec_from_file_location("twitch_feed_under_test", _PATH)
tf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tf)


def _feed(tmp_path, **doc):
    path = tmp_path / "twitch_status.json"
    path.write_text(
        json.dumps(
            {
                "channel": "trilliumsmith",
                "ok": True,
                "updated": 1000.0,
                "live": True,
                "viewers": 3,
                **doc,
            }
        )
    )
    return str(path)


def test_fresh_reading_for_channel_is_returned(tmp_path):
    got = tf.read_status("TrilliumSmith", _feed(tmp_path), now=lambda: 1060.0)
    assert (got["live"], got["viewers"]) == (True, 3)


def test_stale_wrong_channel_failed_and_missing_give_none(tmp_path):
    assert (
        tf.read_status(
            "trilliumsmith", _feed(tmp_path), now=lambda: 1000.0 + tf.MAX_AGE + 1
        )
        is None
    )
    assert tf.read_status("someone", _feed(tmp_path), now=lambda: 1001.0) is None
    assert (
        tf.read_status("trilliumsmith", _feed(tmp_path, ok=False), now=lambda: 1001.0)
        is None
    )
    assert tf.read_status("trilliumsmith", str(tmp_path / "nope.json")) is None


def test_uptime_text():
    start = "2026-12-23T10:00:00Z"

    def at(h, m):
        return datetime(2026, 12, 23, h, m, tzinfo=UTC)

    assert tf.format_uptime(start, now=at(12, 5)) == "2h 5m"
    assert tf.format_uptime(start, now=at(10, 42)) == "42m"
    assert tf.format_uptime("junk") == ""
