"""talon-poll agent: herdr feed document, Twitch status and atomic writes.
Source: task "move herdr tab and twitch polls out of Talon" (docs/poll-agent.md).
herdr and Helix are replaced by functions; no process or request is made."""

import importlib.util
import json
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parent.parent / ".scripts"
_spec = importlib.util.spec_from_file_location(
    "poll_agent", _SCRIPTS / "talon_poll_agent.py"
)
pa = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pa)

TAB = {"label": "Zephyr", "tab_id": "wK:t2", "workspace_id": "wK"}


def test_feed_lists_local_and_each_machine_with_tabs():
    seen = []

    def fetch(host):
        seen.append(host)
        return [TAB] if host == "mini0-zephyr" else []

    doc = pa.build_herdr_feed(["mini0-zephyr"], None, fetch=fetch, now=lambda: 100.0)
    assert sorted(seen, key=str) == [None, "mini0-zephyr"]
    assert doc["hosts"]["mini0-zephyr"] == {"ok": True, "at": 100.0, "tabs": [TAB]}
    assert doc["hosts"][""] == {"ok": True, "at": 100.0, "tabs": []}
    assert doc["machines"] == ["mini0-zephyr"]


def test_failed_leg_keeps_last_good_tabs_marked_not_ok():
    prev = {"hosts": {"vps01": {"ok": True, "at": 50.0, "tabs": [TAB]}}}
    doc = pa.build_herdr_feed(["vps01"], prev, fetch=lambda h: None, now=lambda: 100.0)
    assert doc["hosts"]["vps01"] == {"ok": False, "at": 50.0, "tabs": [TAB]}


def test_atomic_write_leaves_no_temp_file(tmp_path):
    target = tmp_path / "d" / "f.json"
    pa.atomic_write(target, {"a": 1})
    pa.atomic_write(target, {"a": 2})
    assert json.loads(target.read_text()) == {"a": 2}
    assert [p.name for p in target.parent.iterdir()] == ["f.json"]


class Helix:
    def __init__(self, *replies):
        self.replies, self.calls = list(replies), 0

    def __call__(self, url, client_id, bearer):
        self.calls += 1
        return self.replies.pop(0)


class Keys:
    """Keychain stand-in that counts reads. `twitch_auth.keychain_get` answers
    "" for an item the Keychain does not hold."""

    def __init__(self, items=None):
        self.reads = []
        self.items = (
            {"twitch_client_id": "cid", "twitch_oauth_token": "oauth:tok"}
            if items is None
            else items
        )

    def __call__(self, service):
        self.reads.append(service)
        return self.items.get(service, "")


LIVE = {
    "data": [
        {
            "viewer_count": 7,
            "title": "t",
            "game_name": "g",
            "started_at": "2026-12-23T10:00:00Z",
        }
    ]
}


def test_live_stream_reading_and_keychain_read_once_across_polls():
    keys, helix = Keys(), Helix((200, LIVE), (200, {"data": []}), (200, LIVE))
    tw = pa.Twitch("chan", request=helix, get=keys)
    first = tw.poll(now=lambda: 1.0)
    assert (first["ok"], first["live"], first["viewers"], first["game"]) == (
        True,
        True,
        7,
        "g",
    )
    assert tw.poll(now=lambda: 2.0)["live"] is False
    tw.poll(now=lambda: 3.0)
    assert keys.reads == ["twitch_client_id", "twitch_oauth_token"]


def test_unauthorized_backs_off_instead_of_hammering_keychain():
    keys, helix = Keys(), Helix((401, {}), (401, {}))
    tw = pa.Twitch("chan", request=helix, get=keys)
    tw._load = lambda refresh=False: None  # refresh would run curl
    tw.client_id, tw.bearer = "cid", "tok"
    doc = tw.poll(now=lambda: 10.0)
    assert (doc["ok"], doc["error"]) == (False, "unauthorized")
    again = tw.poll(now=lambda: 20.0)
    assert again["error"] == "unauthorized"
    assert helix.calls == 2  # first try + retry after refresh; none during backoff


def test_mac_without_twitch_sign_in_says_so_through_the_backoff():
    """Source: task "mini0 shows no Twitch status". mini0's Keychain holds no
    Twitch items, and its file read "auth backoff", which hid that cause."""
    keys, helix = Keys(items={}), Helix()
    tw = pa.Twitch("trilliumsmith", request=helix, get=keys)
    first = tw.poll(now=lambda: 1000.0)
    during = tw.poll(now=lambda: 1030.0)
    assert (first["ok"], first["error"]) == (False, "no credentials")
    assert (during["ok"], during["error"]) == (False, "no credentials")
    assert keys.reads == ["twitch_client_id", "twitch_oauth_token"]
    tw.poll(now=lambda: 1000.0 + pa.AUTH_BACKOFF)
    assert len(keys.reads) == 4
    assert helix.calls == 0
