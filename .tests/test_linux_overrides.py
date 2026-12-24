"""Linux-only overrides must leave macOS behaviour alone.

The stub talon runtime reports platform "mac"; tests flip it per case.
"""

import importlib.util
from pathlib import Path

import pytest
from talon import app

ROOT = Path(__file__).resolve().parent.parent


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def platform(monkeypatch):
    def set_platform(value):
        monkeypatch.setattr(app, "platform", value, raising=False)

    return set_platform


@pytest.fixture
def state(load_plugin):
    return load_plugin("trillium.plugin.mode_indicator.mode_indicator_state")


def test_sysmon_path_unchanged_on_mac_even_with_env(state, platform, monkeypatch):
    platform("mac")
    monkeypatch.setenv("MONITOR_DATA_DIR", "/elsewhere")
    assert state._sysmon_stats_path() == state.SYSMON_STATS


def test_sysmon_path_linux_env_override_wins(state, platform, monkeypatch):
    platform("linux")
    monkeypatch.setenv("MONITOR_DATA_DIR", "/elsewhere")
    assert state._sysmon_stats_path() == Path("/elsewhere/stats.json")


def test_sysmon_path_linux_uses_xdg_data_home(state, platform, monkeypatch):
    platform("linux")
    monkeypatch.delenv("MONITOR_DATA_DIR", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", "/xdg")
    assert state._sysmon_stats_path() == Path("/xdg/system-monitor/stats.json")


def test_sysmon_path_linux_default_is_local_share(state, platform, monkeypatch):
    platform("linux")
    monkeypatch.delenv("MONITOR_DATA_DIR", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    assert (
        state._sysmon_stats_path()
        == Path.home() / ".local/share/system-monitor/stats.json"
    )


@pytest.fixture
def prefix():
    return _load(
        "herdr_prefix_linux_test", "trillium/plugin/herder/herdr_prefix_linux.py"
    )


def test_prefix_read_from_config(prefix, tmp_path, monkeypatch):
    cfg = tmp_path / "config.toml"
    cfg.write_text('[keys]\nprefix = "ctrl+space"\n')
    monkeypatch.setattr(prefix, "CONFIG", cfg)
    assert prefix.herdr_prefix_key() == "ctrl-space"


@pytest.mark.parametrize("body", [None, "not = [valid", "[keys]\nother = 1\n"])
def test_prefix_falls_back_to_ctrl_b_loudly(
    prefix, tmp_path, monkeypatch, capsys, body
):
    cfg = tmp_path / "config.toml"
    if body is not None:
        cfg.write_text(body)
    monkeypatch.setattr(prefix, "CONFIG", cfg)
    assert prefix.herdr_prefix_key() == "ctrl-b"
    assert "FALLBACK" in capsys.readouterr().out


def test_hyprland_bridge_does_not_poll_off_linux(monkeypatch):
    import talon

    calls = []
    monkeypatch.setattr(
        talon.cron, "interval", lambda *a, **k: calls.append(a), raising=False
    )
    _load("hypr_bridge_test", "linux/hyprland_bridge/hyprland_bridge.py")
    assert calls == []  # stub platform is "mac"


def test_hyprland_spoken_forms():
    bridge = _load("hypr_bridge_forms_test", "linux/hyprland_bridge/hyprland_bridge.py")
    assert {"chrome", "google chrome"} <= bridge._spoken_forms("google-chrome")
    assert "wezterm" in bridge._spoken_forms("org.wezfurlong.wezterm")


# ── Hotkey files: macOS binds cmd, each Linux twin binds super ──

TWINS = [
    "editor",
    "insert_timestamp",
    "keyboard_mode_all",
    "talon_debug",
    "test_mode_all",
]


def _context_and_rules(path):
    """(context header lines, rule lines) of a .talon file, without comments or blank lines."""
    head, _, body = path.read_text().partition("\n-\n")

    def kept(block):
        return [
            line.rstrip()
            for line in block.splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]

    return kept(head), kept(body)


@pytest.mark.parametrize("name", TWINS)
def test_each_mac_hotkey_file_has_a_linux_twin_binding_super_for_cmd(name):
    mac_head, mac_rules = _context_and_rules(ROOT / "trillium" / f"{name}.talon")
    linux_head, linux_rules = _context_and_rules(
        ROOT / "trillium" / f"{name}_linux.talon"
    )
    assert "os: mac" in mac_head and "os: linux" in linux_head
    assert [h for h in mac_head if h != "os: mac"] == [
        h for h in linux_head if h != "os: linux"
    ]
    assert linux_rules == [rule.replace("cmd-", "super-") for rule in mac_rules]


def test_the_pondering_hotkey_is_mac_only_since_handy_owns_it_on_linux():
    head, _ = _context_and_rules(ROOT / "trillium" / "core" / "pondering_hotkey.talon")
    assert head == ["os: mac"]
    assert not (ROOT / "trillium" / "core" / "pondering_hotkey_linux.talon").exists()


# ── Mode indicator: RØDE label and battery ticks, reload catch-up ──


@pytest.fixture
def indicator(load_plugin):
    return load_plugin("trillium.plugin.mode_indicator.mode_indicator")


@pytest.fixture
def rode(load_plugin):
    return load_plugin("trillium.plugin.mode_indicator.rode_battery_linux")


@pytest.mark.parametrize(("linux", "label"), [(True, "RØ"), (False, "Wi")])
def test_a_rode_mic_reads_ro_in_the_circle_only_on_linux(
    indicator, monkeypatch, linux, label
):
    monkeypatch.setattr(indicator, "_LINUX", linux)
    assert indicator._mic_label("Wireless GO II RX") == label
    assert indicator._mic_label("MacBook Pro Microphone") == "Ma"
    assert indicator._mic_label("") == ""


def test_the_indicator_and_the_battery_ticks_find_each_other_by_module_name(
    indicator, rode
):
    import sys

    assert rode.__name__ == indicator._RODE_MODULE
    assert sys.modules[rode._INDICATOR_MODULE] is indicator


def _rode_state(**battery):
    import time

    return {
        "updated": time.time(),
        "rx_present": True,
        "battery": {"receiver": {"ok": True, "percent": 80}, **battery},
    }


def test_battery_ticks_draw_five_squares_per_connected_part(
    rode, monkeypatch, mock_canvas
):
    monkeypatch.setattr(rode, "_LINUX", True)
    monkeypatch.setattr(
        rode,
        "_state",
        _rode_state(
            transmitter1={"connected": True, "percent": 20, "decode_verified": True}
        ),
    )
    monkeypatch.setattr(rode, "_pulse", {})

    rode.draw_ticks(mock_canvas, 100, 30, 6, 30)

    squares = mock_canvas.rects()
    assert len(squares) == 10  # RX and TX1; TX2 is not connected
    lit_tx1 = [s for s in squares[5:] if s[2]["color"].endswith("ff")]
    assert len(lit_tx1) == 2 and lit_tx1[0][2]["color"].startswith(rode.C_ORANGE)


def test_battery_ticks_draw_nothing_off_linux_or_when_the_watcher_is_stale(
    rode, monkeypatch, mock_canvas
):
    monkeypatch.setattr(rode, "_pulse", {})
    monkeypatch.setattr(rode, "_state", _rode_state())
    monkeypatch.setattr(rode, "_LINUX", False)
    rode.draw_ticks(mock_canvas, 100, 30, 6, 30)
    monkeypatch.setattr(rode, "_LINUX", True)
    monkeypatch.setattr(rode, "_state", dict(_rode_state(), updated=0))
    rode.draw_ticks(mock_canvas, 100, 30, 6, 30)
    assert mock_canvas.drawings == []


def test_after_a_reload_the_indicator_draws_the_current_state_at_once(
    indicator, monkeypatch
):
    listeners = []
    monkeypatch.setattr(indicator, "_started", False)
    monkeypatch.setattr(
        indicator.mode_indicator_state, "add_listener", listeners.append
    )
    monkeypatch.setattr(
        indicator.mode_indicator_state,
        "snapshot",
        lambda: {"mode": "dictation", "microphone": "Wireless GO II RX"},
    )
    monkeypatch.setattr(indicator, "update_indicator", lambda: None)
    monkeypatch.setattr(indicator, "_state", dict(indicator._state))

    indicator.on_ready()
    indicator.on_ready()

    assert listeners == [indicator.on_state_change]
    assert indicator._state["mode"] == "dictation"


@pytest.mark.parametrize(("value", "timers"), [("linux", ["2s"]), ("mac", [])])
def test_the_reload_timer_is_set_only_on_linux(
    platform, load_plugin, monkeypatch, value, timers
):
    import talon

    after = []
    monkeypatch.setattr(talon.cron, "after", lambda delay, fn: after.append(delay))
    platform(value)
    load_plugin("trillium.plugin.mode_indicator.mode_indicator_state")
    assert after == timers


def test_alter_also_focuses_the_altar_tab_on_linux(monkeypatch):
    from plugin.recall import herdr_tab_voice_linux as voice

    altar = {"label": "💎 Altar", "tab_id": "w1:t1", "workspace_id": "w1"}
    monkeypatch.setattr(voice.herdr_tabs, "merge_tabs", lambda: [(None, altar)])
    monkeypatch.setattr(voice, "foreground_host", lambda: None)
    monkeypatch.setattr(voice.herdr_tab_voice, "_blocked_names", lambda: set())
    monkeypatch.setattr(voice.recall_state, "is_forbidden", lambda key: False)

    names = voice._build_names()

    assert names["alter"] == names["Altar"] == "Altar"
