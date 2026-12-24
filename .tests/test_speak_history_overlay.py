"""Saying "spoken history" must draw the entries, the playing one and the clause letters.

Source: on Dec 24 2026 the action raised `TypeError: update() got an unexpected keyword
argument 'playing_history_id'` with the overlay already up, so it stayed empty: commit
e02c8b0a had brought speak_history.py's half of a change without the overlay's half.
Each test therefore opens the overlay through the action and reads what is drawn.
"""

import json
import sys
from types import SimpleNamespace

import pytest
import talon
from talon.canvas import Canvas, MouseEvent
from talon.skia.canvas import Canvas as SkiaCanvas

# What `speak --history` and `speak --queue` print, as speak's lib/speakd/history.py
# and playback.py build them.
HISTORY = {
    "ok": True,
    "total": 2,
    "entries": [
        {
            "id": 4182,
            "text": "Tests pass on main, the pull request is ready for review.",
            "caller": "massage",
            "session": "51234",
            "voice": "af_heart",
            "spoken_at": "2026-12-24T10:58:12+00:00",
        },
        {
            "id": 4181,
            "text": "The build finished in four minutes, two warnings are left.",
            "caller": ".talon",
            "session": "50877",
            "voice": "am_michael",
            "spoken_at": "2026-12-24T10:41:03+00:00",
        },
    ],
}
QUEUE = {
    "pending": 0,
    "items": [],
    "paused": False,
    "playing": {
        "id": 97,
        "text": "Tests pass on main, the pull request is ready for review.",
        "history_id": 4182,
        "clause_idx": 1,
        "clause_text": "the pull request is ready for review.",
    },
}

# Stands in for speak's lib/speakd/text.py, which this repo does not carry.
SPEAKD_TEXT = """
def split_clauses(text):
    return text.split(", ")
"""


@pytest.fixture
def spoken(tmp_path, monkeypatch, load_plugin, talon_cron):
    """The loaded plugin, with speak answering HISTORY and QUEUE.

    `drawn()` redraws the open overlay and returns the Skia canvas it drew on.
    """
    package = tmp_path / "code/speak/lib/speakd"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    (package / "text.py").write_text(SPEAKD_TEXT)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(sys, "path", [p for p in sys.path if "code/speak" not in p])
    for name in [m for m in sys.modules if m.split(".")[0] == "speakd"]:
        monkeypatch.delitem(sys.modules, name)

    canvases = []
    from_screen = Canvas.from_screen
    monkeypatch.setattr(
        Canvas,
        "from_screen",
        lambda screen: canvases.append(from_screen(screen)) or canvases[-1],
    )

    plugin = load_plugin("trillium.plugin.speak_history.speak_history")

    def run(args, **kwargs):
        return SimpleNamespace(
            stdout=json.dumps(QUEUE if "--queue" in args else HISTORY)
        )

    # Not a stand-in binary: speak_history gives `speak --queue` half a second, which a
    # busy computer can spend on starting a process.
    monkeypatch.setattr(plugin, "subprocess", SimpleNamespace(run=run))

    def drawn():
        surface = SkiaCanvas()
        canvases[-1].trigger_draw(surface)
        return surface

    yield SimpleNamespace(
        plugin=plugin,
        kit=load_plugin("trillium.utils.overlay_kit"),
        overlay=load_plugin("trillium.plugin.speak_history.speak_history_overlay"),
        drawn=drawn,
        click=lambda x, y: canvases[-1].trigger_mouse(MouseEvent(x, y)),
    )
    talon.actions.user.speak_history_stop()
    for name in [m for m in sys.modules if m.split(".")[0] == "speakd"]:
        del sys.modules[name]


def text_y(surface, words):
    """Where `words` were drawn; fails unless they were drawn exactly once."""
    [y] = [y for _, _, y, text, _ in surface.texts() if text == words]
    return y


def text_color(surface, words):
    [paint] = [paint for _, _, _, text, paint in surface.texts() if text == words]
    return paint["color"]


def rows_marked(surface, color):
    """The clauses that a bar or fill of `color` runs alongside."""
    clauses = [c for e in HISTORY["entries"] for c in e["text"].split(", ")]
    spans = [
        (rect.y, rect.y + rect.height)
        for _, rect, paint in surface.rects()
        if paint["color"] == color
    ]
    return [
        clause
        for clause in clauses
        if any(top <= text_y(surface, clause) <= bottom for top, bottom in spans)
    ]


def clause_letters(surface):
    """Each clause letter drawn, with the clause on its line."""
    texts = {(y, text) for _, _, y, text, _ in surface.texts()}
    clauses = [c for e in HISTORY["entries"] for c in e["text"].split(", ")]
    return {
        letter: next(c for c in clauses if (y, c) in texts)
        for y, letter in texts
        if letter in ("a.", "b.", "c.")
    }


def test_spoken_history_draws_the_entries_and_marks_the_playing_one(spoken):
    talon.actions.user.speak_history_show("")

    surface = spoken.drawn()
    assert text_y(surface, "bolt.") == text_y(surface, "massage")
    assert text_y(surface, "cross.") == text_y(surface, ".talon")
    assert rows_marked(surface, spoken.kit.HIGHLIGHT_PLAYING) == [
        "Tests pass on main",
        "the pull request is ready for review.",
    ]
    active = spoken.overlay.CLAUSE_ACTIVE
    assert text_color(surface, "the pull request is ready for review.") == active
    assert text_color(surface, "Tests pass on main") != active
    assert clause_letters(surface) == {}


def test_a_spoken_shape_letters_the_clauses_of_its_entry(spoken):
    talon.actions.user.speak_history_show("")
    talon.actions.user.speak_history_select_shape("cross")

    surface = spoken.drawn()
    assert clause_letters(surface) == {
        "a.": "The build finished in four minutes",
        "b.": "two warnings are left.",
    }
    assert rows_marked(surface, spoken.kit.HIGHLIGHT_SELECTED) == [
        "The build finished in four minutes",
        "two warnings are left.",
    ]


def test_a_shape_still_selects_after_reopening_an_unchanged_history(spoken):
    talon.actions.user.speak_history_show("")
    talon.actions.user.speak_history_stop()
    talon.actions.user.speak_history_show("")
    talon.actions.user.speak_history_select_shape("cross")

    assert list(clause_letters(spoken.drawn())) != []


def test_a_click_outside_the_panels_ends_the_commands_and_the_polling(spoken):
    talon.actions.user.speak_history_show("")
    spoken.drawn()
    assert spoken.plugin.history_ctx.tags == ["user.speak_history_active"]
    assert len(talon.Cron._jobs) == 1

    spoken.click(1, 1)

    assert spoken.plugin.history_ctx.tags == []
    assert talon.Cron._jobs == []
