"""Hold-until-click dictation (TRT-31 answer): the tag holds speech.timeout at 600 s
and the tongue click releases it."""

import importlib.util
from pathlib import Path

import pytest

_PATH = Path(__file__).parent.parent / "trillium" / "core" / "dictation_hold.py"


@pytest.fixture
def dh(talon_actions):
    spec = importlib.util.spec_from_file_location(
        "trillium.core.dictation_hold_under_test", _PATH
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    modes = []
    talon_actions.register_test_action(
        "user", "dictation_mode", lambda: modes.append("dictation")
    )
    module.modes = modes
    module.toggle_ctx.tags = []
    return module


def test_start_enters_dictation_and_sets_tag(dh):
    dh.start()
    assert dh.modes == ["dictation"]
    assert dh.is_holding()


def test_hold_timeout_is_600_seconds(dh):
    assert dh.hold_settings_ctx.settings == {"speech.timeout": 600}


def test_tongue_click_releases_hold(dh, counted_sounds):
    dh.start()
    dh.HoldNoiseActions.noise_tongue_click()
    assert not dh.is_holding()
    # Intent (the ask): count sound interactions and what each did.
    assert counted_sounds() == [("tongue-click", "finish")]


def test_click_without_hold_is_harmless(dh):
    dh.end()
    assert not dh.is_holding()


def test_forgotten_hold_ends_by_itself(dh):
    import talon

    dh.start()
    talon.cron.trigger()
    assert not dh.is_holding()
