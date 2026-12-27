"""Speak history must load on every computer, and run that computer's own speak.

Source: the Linux laptop has no ~/code/speak, and every Talon start there on Dec 23 2026
logged `ModuleNotFoundError: No module named 'speakd'` from speak_history.py, which took
all of its voice commands with it. The speak binary's path was also one Mac's home folder.
"""

import json
import sys

import pytest

HISTORY = {
    "total": 1,
    "entries": [
        {
            "id": 7,
            "text": "The build passed on main. Two tests were skipped.",
            "spoken_at": "2026-12-24T10:00:00+00:00",
        }
    ],
}

# Stands in for the speak repo's lib/speakd/text.py, which this repo does not carry.
SPEAKD_TEXT = """
def split_clauses(text):
    return [part.rstrip(".") for part in text.split(". ")]
"""


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A home folder with no speak checkout, and no speakd left over from another one."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(sys, "path", [p for p in sys.path if "code/speak" not in p])
    for name in [m for m in sys.modules if m.split(".")[0] == "speakd"]:
        monkeypatch.delitem(sys.modules, name)
    yield tmp_path
    for name in [m for m in sys.modules if m.split(".")[0] == "speakd"]:
        del sys.modules[name]


@pytest.fixture
def speak_checkout(home, python_tool):
    """Give `home` a speak checkout whose binary answers with HISTORY."""
    package = home / "code/speak/lib/speakd"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    (package / "text.py").write_text(SPEAKD_TEXT)
    binary = home / "code/speak/bin/speak"
    binary.parent.mkdir()
    python_tool(binary, f"print({json.dumps(HISTORY)!r})")


def test_loads_without_a_speak_checkout(home, load_plugin):
    module = load_plugin("trillium.plugin.speak_history.speak_history")

    assert callable(module.Actions.speak_history_pause)


def test_history_comes_from_the_speak_under_this_home(speak_checkout, load_plugin):
    module = load_plugin("trillium.plugin.speak_history.speak_history")

    entries, total = module._fetch_entries(8, 0)

    assert total == 1
    assert [entry["id"] for entry in entries] == [7]
    assert entries[0]["clauses"] == [
        "The build passed on main",
        "Two tests were skipped",
    ]
