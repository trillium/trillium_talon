"""herdr_tabs resolver: label -> (workspace, tab), duplicates, ssh argv, herdr down.
subprocess is mocked; no real herdr/focus/open call is ever made."""

import importlib.util
import json
import subprocess
import threading
from concurrent.futures import wait
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parent.parent / "plugin" / "recall" / "herdr_tabs.py"
_spec = importlib.util.spec_from_file_location("herdr_tabs_under_test", _PATH)
ht = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ht)

TABS = [
    {"label": "mayor", "tab_id": "wY7:t5Q", "workspace_id": "wY7"},
    {"label": "Fixer", "tab_id": "wY5:t8F", "workspace_id": "wY5"},
    {"label": "1", "tab_id": "wA:t1", "workspace_id": "wA"},
    {"label": "1", "tab_id": "wB:t1", "workspace_id": "wB"},
    {"label": "", "tab_id": "wC:t1", "workspace_id": "wC"},
]


class Run:
    def __init__(self, tabs=TABS, exc=None):
        self.calls = []
        self.tabs, self.exc = tabs, exc

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        if self.exc:
            raise self.exc
        out = json.dumps({"result": {"tabs": self.tabs}})
        return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")


@pytest.fixture(autouse=True)
def fresh(monkeypatch, tmp_path):
    # The real feed exists on a Mac running the agent; tests start without one.
    monkeypatch.setattr(ht, "FEED_PATH", str(tmp_path / "absent.json"))
    ht._cache.clear()
    ht._misses.clear()
    run = Run()
    monkeypatch.setattr(ht.subprocess, "run", run)
    return run


def test_resolve_case_insensitive():
    assert ht.resolve("MAYOR") == ("wY7", "wY7:t5Q")
    assert ht.resolve("fixer") == ("wY5", "wY5:t8F")
    assert ht.resolve(" Fixer ") == ("wY5", "wY5:t8F")


def test_duplicate_label_refused():
    assert ht.resolve("1") is None


def test_missing_and_empty_label():
    assert ht.resolve("nope") is None
    assert ht.resolve("") is None


def test_unique_labels_skips_dupes_and_empty():
    assert ht.unique_labels(TABS) == {"mayor": "mayor", "fixer": "Fixer"}


def test_herdr_unavailable_returns_none(monkeypatch):
    monkeypatch.setattr(ht.subprocess, "run", Run(exc=FileNotFoundError("herdr")))
    assert ht.resolve("mayor") is None
    assert ht.fetch_tabs() is None
    assert ht.focus_tab("mayor") is False


def test_bad_json_returns_none(monkeypatch):
    monkeypatch.setattr(
        ht.subprocess,
        "run",
        lambda argv, **kw: subprocess.CompletedProcess(argv, 0, stdout="garbage"),
    )
    assert ht.fetch_tabs() is None


def test_failed_refresh_keeps_previous_cache(monkeypatch):
    assert ht.resolve("mayor")
    monkeypatch.setattr(ht.subprocess, "run", Run(exc=OSError("down")))
    ht.refresh()
    assert ht.get_tabs(allow_fetch=False)


def test_cache_ttl_avoids_second_subprocess(fresh):
    ht.resolve("mayor")
    ht.resolve("fixer")
    assert len(fresh.calls) == 1


def test_no_fetch_mode_never_runs_subprocess(fresh):
    assert ht.get_tabs(allow_fetch=False) == []
    assert ht.resolve("mayor", allow_fetch=False) is None
    assert fresh.calls == []


def test_machine_command_construction():
    assert ht.herdr_cmd(["tab", "list"]) == ["herdr", "tab", "list"]
    assert ht.herdr_cmd(["tab", "list"], "box") == [
        "herdr",
        "--machine",
        "box",
        "tab",
        "list",
    ]
    assert ht.focus_commands("w1", "w1:t2", "box") == [
        ["herdr", "--machine", "box", "workspace", "focus", "w1"],
        ["herdr", "--machine", "box", "tab", "focus", "w1:t2"],
        ["open", "-a", "WezTerm"],
    ]


def test_remote_fetch_uses_machine_and_separate_cache(fresh):
    assert ht.resolve("mayor", host="box") == ("wY7", "wY7:t5Q")
    assert fresh.calls[0][:3] == ["herdr", "--machine", "box"]
    ht.resolve("mayor")
    assert len(fresh.calls) == 2


def test_focus_tab_runs_three_commands_in_order(fresh):
    assert ht.focus_tab("mayor") is True
    assert fresh.calls[1:] == [
        ["herdr", "workspace", "focus", "wY7"],
        ["herdr", "tab", "focus", "wY7:t5Q"],
        ["open", "-a", "WezTerm"],
    ]


def test_focus_unknown_runs_nothing_but_list(fresh):
    assert ht.focus_tab("nope") is False
    assert fresh.calls == [["herdr", "tab", "list"]]


EMOJI_TABS = [
    {"label": "\U0001f48e\U0001f48e Fixer", "tab_id": "w1:t1", "workspace_id": "w1"},
    {"label": "\U0001f48e\U0001f451 mayor", "tab_id": "w2:t1", "workspace_id": "w2"},
    {
        "label": "\u2764\ufe0f\u200d\U0001f525 hot",
        "tab_id": "w3:t1",
        "workspace_id": "w3",
    },
    {"label": "\U0001f48e", "tab_id": "w4:t1", "workspace_id": "w4"},
    {"label": "\U0001f451 dup", "tab_id": "w5:t1", "workspace_id": "w5"},
    {"label": "\U0001f48e dup", "tab_id": "w6:t1", "workspace_id": "w6"},
]


def test_clean_label():
    assert ht.clean_label("\U0001f48e\U0001f48e Fixer") == "Fixer"
    assert ht.clean_label("  \u2764\ufe0f\u200d\U0001f525 hot  ") == "hot"
    assert ht.clean_label("\U0001f48e") == ""
    assert ht.clean_label("a-b") == "a-b"


def test_emoji_labels_match_stripped_text(monkeypatch):
    monkeypatch.setattr(ht.subprocess, "run", Run(tabs=EMOJI_TABS))
    assert ht.resolve("fixer") == ("w1", "w1:t1")
    assert ht.resolve("MAYOR") == ("w2", "w2:t1")
    assert ht.resolve("hot") == ("w3", "w3:t1")


def test_emoji_only_label_skipped_and_stripped_dupes_refused(monkeypatch):
    monkeypatch.setattr(ht.subprocess, "run", Run(tabs=EMOJI_TABS))
    assert ht.resolve("") is None
    assert ht.resolve("dup") is None
    assert ht.unique_labels(EMOJI_TABS) == {
        "fixer": "Fixer",
        "mayor": "mayor",
        "hot": "hot",
    }


# --- multi-host ---

ZEPHYR = [{"label": "💎0️⃣ Zephyr", "tab_id": "wK:t2", "workspace_id": "wK"}]


class MultiRun:
    """Per-host fake: host (or None) -> tabs list, or an exception to raise."""

    def __init__(self, by_host):
        self.by_host, self.calls = by_host, []

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        host = argv[2] if argv[1:2] == ["--machine"] else None
        val = self.by_host.get(host)
        if isinstance(val, Exception):
            raise val
        out = json.dumps({"result": {"tabs": val or []}})
        return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")


def _multi(monkeypatch, by_host):
    run = MultiRun(by_host)
    monkeypatch.setattr(ht.subprocess, "run", run)
    return run


def test_remote_tab_resolves_and_focuses_with_machine_argv(monkeypatch):
    run = _multi(monkeypatch, {None: TABS, "mini0": ZEPHYR})
    ht.refresh_all(["mini0"])
    assert ht.resolve_any("zephyr", ["mini0"]) == ("mini0", "wK", "wK:t2")
    run.calls.clear()
    assert ht.focus_any("Zephyr", ["mini0"]) is True
    assert run.calls == [
        ["herdr", "--machine", "mini0", "workspace", "focus", "wK"],
        ["herdr", "--machine", "mini0", "tab", "focus", "wK:t2"],
        ["open", "-a", "WezTerm"],
    ]


def test_resolve_any_runs_no_subprocess(monkeypatch):
    run = _multi(monkeypatch, {None: TABS, "mini0": ZEPHYR})
    assert ht.resolve_any("zephyr", ["mini0"]) is None  # cold cache
    assert run.calls == []


def test_unreachable_host_skipped_then_dropped(monkeypatch):
    run = _multi(monkeypatch, {None: TABS, "mini0": ZEPHYR})
    ht.refresh_all(["mini0"])
    run.by_host["mini0"] = subprocess.TimeoutExpired("ssh", 5)
    for _ in range(ht.MAX_MISSES - 1):
        ht.refresh_all(["mini0"])
        assert ht.resolve_any("zephyr", ["mini0"]) == ("mini0", "wK", "wK:t2")
        assert ht.resolve_any("mayor", ["mini0"])[0] is None  # local unaffected
    ht.refresh_all(["mini0"])
    assert ht.resolve_any("zephyr", ["mini0"]) is None
    assert ht.resolve_any("mayor", ["mini0"]) == (None, "wY7", "wY7:t5Q")


def test_cross_host_duplicate_refused(monkeypatch):
    dup = [{"label": "💎 Mayor", "tab_id": "wZ:t1", "workspace_id": "wZ"}]
    _multi(monkeypatch, {None: TABS, "mini0": dup + ZEPHYR})
    merged = ht.refresh_all(["mini0"])
    assert ht.resolve_any("mayor", ["mini0"]) is None
    assert "mayor" not in ht.unique_labels_all(merged)
    assert "zephyr" in ht.unique_labels_all(merged)


def test_local_only_unchanged(monkeypatch):
    _multi(monkeypatch, {None: TABS})
    merged = ht.refresh_all([])
    assert ht.resolve_any("fixer", []) == (None, "wY5", "wY5:t8F")
    assert set(ht.unique_labels_all(merged)) == {"mayor", "fixer"}


def test_voice_labels_exclude_fm_workers(monkeypatch):
    tabs = [
        {"label": "fm-advisor", "tab_id": "w1:t1", "workspace_id": "w1"},
        {"label": "💎 FM-Scout", "tab_id": "w1:t2", "workspace_id": "w1"},
    ]
    _multi(monkeypatch, {None: TABS, "mini0": ZEPHYR + tabs})
    merged = ht.refresh_all(["mini0"])
    assert set(ht.voice_labels(merged)) == {"mayor", "fixer", "zephyr"}


def test_extra_allowed_readmits_fm_label(monkeypatch):
    tabs = [{"label": "fm-advisor", "tab_id": "w1:t1", "workspace_id": "w1"}]
    _multi(monkeypatch, {None: tabs})
    monkeypatch.setattr(ht, "EXTRA_ALLOWED", ["FM-Advisor"])
    merged = ht.refresh_all([])
    assert set(ht.voice_labels(merged)) == {"fm-advisor"}


# --- worker threads ---


def test_threads_start_as_the_module_loads_and_never_per_refresh(monkeypatch, tmp_path):
    """Talon logs a stack-trace warning for every thread a user script starts. A pool
    made per refresh started new threads at every 10 s tick: about 57,000 warnings a
    day in one Mac's Talon log. The pool's threads start while the module loads, one
    for this Mac and one per enabled herdr machine, and refreshes start none."""

    def run(argv, **kw):
        if argv[1:] == ["machine", "list"]:
            out = MACHINE_LIST
        else:
            remote = argv[2] if argv[1:2] == ["--machine"] else None
            tabs = {None: TABS, "mini0-zephyr": ZEPHYR}.get(remote, [])
            out = json.dumps({"result": {"tabs": tabs}})
        return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setenv("TALON_POLL_DIR", str(tmp_path))  # no agent feed: the pool path
    started = []
    real_start = threading.Thread.start

    def recording_start(thread):
        started.append(thread.name)
        real_start(thread)

    monkeypatch.setattr(threading.Thread, "start", recording_start)
    spec = importlib.util.spec_from_file_location("herdr_tabs_fresh_load", _PATH)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    try:
        at_load = list(started)
        for _ in range(10):
            loaded.refresh_all()
        # MACHINE_LIST enables three machines: this Mac's thread plus three.
        assert len(at_load) == 4
        assert started[len(at_load) :] == []
        assert loaded.resolve_any("zephyr") == ("mini0-zephyr", "wK", "wK:t2")
    finally:
        loaded._pool.shutdown()


class GatedRun(MultiRun):
    """A remote leg waits for `release`, the way an unreachable machine holds its
    `herdr --machine` call until TIMEOUT."""

    def __init__(self, by_host):
        super().__init__(by_host)
        self.release = threading.Event()

    def __call__(self, argv, **kw):
        if "--machine" in argv:
            self.release.wait(10)
        return super().__call__(argv, **kw)


def test_slow_machine_is_asked_once_while_it_is_still_answering(monkeypatch):
    """A tick that asked an unreachable machine again while its last call still waited
    would queue one more 5 s call per tick and take the workers the other hosts need."""
    run = GatedRun({None: TABS, "mini0": ZEPHYR})
    monkeypatch.setattr(ht.subprocess, "run", run)
    first = ht.start_refresh(["mini0"])
    second = ht.start_refresh(["mini0"])
    run.release.set()
    wait(first + second)
    remote_calls = [argv for argv in run.calls if "--machine" in argv]
    assert remote_calls == [["herdr", "--machine", "mini0", "tab", "list"]]


# --- local next / previous ---


def _t(ws, n, focused=False):
    return {"workspace_id": ws, "tab_id": f"{ws}:t{n}", "number": n, "focused": focused}


STEP_TABS = [
    _t("wA", 50),
    _t("wA", 7, focused=True),  # number is NOT the visual order; list order is
    _t("wA", 90),
    _t("wB", 1),
    _t("wB", 2),
]


def test_adjacent_follows_list_order_not_number():
    assert ht.adjacent_tab_id(STEP_TABS, 1) == "wA:t90"
    assert ht.adjacent_tab_id(STEP_TABS, -1) == "wA:t50"


def test_adjacent_wraps_around():
    last = [_t("wA", 1), _t("wA", 2), _t("wA", 3, focused=True)]
    assert ht.adjacent_tab_id(last, 1) == "wA:t1"
    first = [_t("wA", 1, focused=True), _t("wA", 2), _t("wA", 3)]
    assert ht.adjacent_tab_id(first, -1) == "wA:t3"


def test_adjacent_single_tab_and_no_focus_are_noops():
    assert ht.adjacent_tab_id([_t("wA", 1, focused=True)], 1) is None
    assert ht.adjacent_tab_id([_t("wA", 1), _t("wA", 2)], 1) is None
    assert ht.adjacent_tab_id([], 1) is None
    assert ht.adjacent_tab_id(None, -1) is None
    assert ht.adjacent_tab_id([{"focused": True}], 1) is None


def test_adjacent_workspace_isolation():
    tabs = [_t("wA", 1), _t("wB", 1, focused=True), _t("wA", 2), _t("wB", 2)]
    assert ht.adjacent_tab_id(tabs, 1) == "wB:t2"
    assert ht.adjacent_tab_id(tabs, -1) == "wB:t2"


def test_step_local_tab_runs_local_focus_only(fresh):
    fresh.tabs = STEP_TABS
    assert ht.step_local_tab(1) is True
    assert fresh.calls == [
        ["herdr", "tab", "list"],
        ["herdr", "tab", "focus", "wA:t90"],
    ]
    assert all(c[0] != "ssh" for c in fresh.calls)


def test_step_local_tab_never_raises(monkeypatch):
    monkeypatch.setattr(ht.subprocess, "run", Run(exc=FileNotFoundError("herdr")))
    assert ht.step_local_tab(1) is False


def test_step_local_tab_noop_runs_no_focus(fresh):
    fresh.tabs = [_t("wA", 1, focused=True)]
    assert ht.step_local_tab(-1) is False
    assert fresh.calls == [["herdr", "tab", "list"]]


# --- host list built from `herdr machine list` ---

MACHINE_LIST = "\n".join(
    [
        "a1\tmini0-zephyr\tmini0\tdefault\tenabled",
        "b2\tm1studio1\tm1studio1@host.ts.net\tdefault\tenabled",
        "c3\tm2mini0\tm2mini0@host2.ts.net\tdefault\tenabled",
        "d4\told-box\told-box\tdefault\tdisabled",
        "garbage line",
    ]
)


def test_machine_labels_enabled_only(monkeypatch):
    monkeypatch.setattr(
        ht.subprocess,
        "run",
        lambda argv, **kw: subprocess.CompletedProcess(
            argv, 0, stdout=MACHINE_LIST, stderr=""
        ),
    )
    assert ht._machine_labels() == ["mini0-zephyr", "m1studio1", "m2mini0"]


def test_machine_labels_never_raises(monkeypatch):
    def boom(argv, **kw):
        raise FileNotFoundError("herdr")

    monkeypatch.setattr(ht.subprocess, "run", boom)
    assert ht._machine_labels() == ["mini0", "mini1"]


def test_machine_labels_empty_list_falls_back(monkeypatch):
    monkeypatch.setattr(
        ht.subprocess,
        "run",
        lambda argv, **kw: subprocess.CompletedProcess(argv, 0, stdout="", stderr=""),
    )
    assert ht._machine_labels() == ["mini0", "mini1"]


def test_stutter_and_dozer_resolve(monkeypatch):
    stutter = [{"label": "💎🎛️ Stutter", "tab_id": "wS:t1", "workspace_id": "wS"}]
    dozer = [{"label": "💎🚜 Dozer", "tab_id": "wD:t1", "workspace_id": "wD"}]
    _multi(monkeypatch, {None: TABS, "m1studio1": stutter, "m2mini0": dozer})
    hosts = ["m1studio1", "m2mini0"]
    ht.refresh_all(hosts)
    assert ht.resolve_any("Stutter", hosts) == ("m1studio1", "wS", "wS:t1")
    assert ht.resolve_any("Dozer", hosts) == ("m2mini0", "wD", "wD:t1")


# --- talon-poll agent feed: Talon lists tabs from the file, no subprocess ---
# Source: task "move herdr tab and twitch polls out of Talon" (docs/poll-agent.md).


def _write_feed(path, hosts, updated=None):
    import time

    doc = {"updated": time.time() if updated is None else updated, "hosts": hosts}
    path.write_text(json.dumps(doc))


def test_fresh_feed_fills_cache_without_any_subprocess(fresh, tmp_path, monkeypatch):
    feed = tmp_path / "herdr_tabs.json"
    zephyr = [{"label": "Zephyr", "tab_id": "wK:t2", "workspace_id": "wK"}]
    _write_feed(
        feed,
        {
            "": {"ok": True, "at": 1, "tabs": TABS},
            "mini0": {"ok": True, "at": 1, "tabs": zephyr},
        },
    )
    monkeypatch.setattr(ht, "FEED_PATH", str(feed))
    merged = ht.refresh_all(["mini0"])
    assert fresh.calls == []
    assert ht.resolve_any("zephyr", ["mini0"]) == ("mini0", "wK", "wK:t2")
    assert ("mini0", zephyr[0]) in merged


def test_stale_feed_falls_back_to_live_list(fresh, tmp_path, monkeypatch):
    feed = tmp_path / "herdr_tabs.json"
    _write_feed(feed, {"": {"ok": True, "at": 1, "tabs": []}}, updated=1.0)
    monkeypatch.setattr(ht, "FEED_PATH", str(feed))
    ht.refresh_all([])
    assert fresh.calls == [["herdr", "tab", "list"]]
    assert ht.resolve("mayor") == ("wY7", "wY7:t5Q")


def test_failed_feed_leg_counts_misses_then_drops_host(tmp_path, monkeypatch):
    feed = tmp_path / "herdr_tabs.json"
    monkeypatch.setattr(ht, "FEED_PATH", str(feed))
    ok = {
        "": {"ok": True, "at": 1, "tabs": []},
        "mini0": {"ok": True, "at": 1, "tabs": TABS},
    }
    bad = {"": ok[""], "mini0": {"ok": False, "at": 1, "tabs": TABS}}
    _write_feed(feed, ok)
    ht.refresh_all(["mini0"])
    _write_feed(feed, bad)
    for _ in range(ht.MAX_MISSES - 1):
        ht.refresh_all(["mini0"])
    assert ht.get_tabs("mini0", allow_fetch=False) != []
    ht.refresh_all(["mini0"])
    assert ht.get_tabs("mini0", allow_fetch=False) == []


def test_a_machine_enabled_after_import_joins_hosts_in_place(monkeypatch):
    """Readers keep a reference to HOSTS, so refresh_hosts changes that same list."""
    hosts = ["mini0"]
    monkeypatch.setattr(ht, "HOSTS", hosts)
    listing = "m1\tmini0\tmini0\ts\tenabled\nm2\tmini1\tmini1\ts\tenabled\nm3\told\told\ts\tdisabled\n"
    monkeypatch.setattr(
        ht.subprocess,
        "run",
        lambda argv, **kw: subprocess.CompletedProcess(
            argv, 0, stdout=listing, stderr=""
        ),
    )

    ht.refresh_hosts()

    assert ht.HOSTS is hosts and hosts == ["mini0", "mini1"]
