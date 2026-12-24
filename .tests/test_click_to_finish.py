"""Tests for the pondering follow/steer submit-method logic."""

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import talon
from talon import ui

if not hasattr(talon, "speech_system"):
    talon.speech_system = MagicMock()

_PATH = Path(__file__).parent.parent / "trillium" / "core" / "click_to_finish.py"


@pytest.fixture
def cf(talon_actions):
    spec = importlib.util.spec_from_file_location(
        "trillium.core.click_to_finish_under_test", _PATH
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    keys = []
    # A test action, removed after the test. monkeypatch.setattr on the shared
    # actions object would restore `key` as an instance attribute that hides
    # every later test's own key action.
    talon_actions.register_test_action("", "key", keys.append)
    module.keys = keys
    return module


def _focus(monkeypatch, title):
    monkeypatch.setattr(ui, "active_window", lambda: ui.Window(title=title))


@pytest.mark.parametrize("title", ["π - trillium_talon", "pi - ~/work", "Pi"])
def test_pi_titles_detected(cf, monkeypatch, title):
    _focus(monkeypatch, title)
    assert cf._is_pi_terminal()


@pytest.mark.parametrize("title", ["pip install foo", "zsh", "", "Google Chrome"])
def test_non_pi_titles_rejected(cf, monkeypatch, title):
    _focus(monkeypatch, title)
    assert not cf._is_pi_terminal()


def test_setting_word_only_when_alone(cf):
    assert cf._setting_word(["follow"]) == "follow"
    assert cf._setting_word(["Steer"]) == "steer"
    assert cf._setting_word(["follow", "up"]) is None
    assert cf._setting_word([]) is None
    assert cf._setting_word(["hello"]) is None


def test_pi_default_is_follow_on(cf, monkeypatch):
    _focus(monkeypatch, "π - repo")
    cf._submit()
    assert cf.keys == ["alt-enter"]


def test_pi_steer_uses_plain_enter(cf, monkeypatch):
    _focus(monkeypatch, "π - repo")
    cf._set_submit_method("steer")
    cf._submit()
    assert cf.keys == ["enter"]
    cf._set_submit_method("follow")
    cf._submit()
    assert cf.keys == ["enter", "alt-enter"]


def test_non_pi_always_plain_enter(cf, monkeypatch):
    _focus(monkeypatch, "zsh")
    cf._submit()
    assert cf.keys == ["enter"]


def test_pondering_sounds_are_counted_by_what_they_did(cf, monkeypatch, counted_sounds):
    # Intent (the ask): count sound interactions and what each did.
    monkeypatch.setattr(cf, "_submit_and_exit", lambda: None)
    cf.PonderingNoiseActions.noise_tongue_click()
    cf.PonderingNoiseActions.noise_cmere()
    assert counted_sounds() == [("tongue-click", "finish"), ("kitty-cmere", "none")]
