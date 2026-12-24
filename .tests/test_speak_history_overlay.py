"""Saying "spoken history" must draw the entries, the playing one and the clause letters.

Source: on Dec 24 2026 the action raised `TypeError: update() got an unexpected keyword
argument 'playing_history_id'` with the overlay already up, so it stayed empty: commit
e02c8b0a had brought speak_history.py's half of a change without the overlay's half.
Each test therefore opens the overlay through the action and reads what is drawn.

Every entry must also be readable and pickable however long the spoken texts are. Source:
the same day eight entries of seven clauses ran past the bottom of a 1728 x 1117 screen,
and "next" went on to the ninth.
"""

import json
import sys
from types import SimpleNamespace

import pytest
import talon
from talon import ui
from talon.canvas import Canvas, MouseEvent
from talon.skia.canvas import Canvas as SkiaCanvas

# What `speak --history` and `speak --queue` print, as speak's lib/speakd/history.py
# and playback.py build them.
ENTRIES = [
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
]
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

SHAPES = ["bolt", "cross", "curve", "ex", "eye", "fox", "frame", "hole"]

# Seven clauses each, so a 1080 pixel high screen holds four of them.
REPORTS = [
    ", ".join(
        [
            f"Build {n} is done",
            f"it took {n} minutes",
            f"build {n} left two warnings",
            f"one is in file {n}",
            f"one is in test {n}",
            f"I fixed both for build {n}",
            f"now build {n} is clean.",
        ]
    )
    for n in range(4, 13)
]
# One clause a line, so more lines than any screen the overlay opens on.
REVIEW = ", ".join(f"page {n} of the plan reads well" for n in range(1, 71))

# Stands in for speak's lib/speakd/text.py, which this repo does not carry.
SPEAKD_TEXT = """
def split_clauses(text):
    return text.split(", ")
"""


@pytest.fixture
def spoken(tmp_path, monkeypatch, load_plugin, talon_cron):
    """The loaded plugin, with speak answering QUEUE and the wanted part of `entries`.

    `drawn()` redraws the open overlay and returns the Skia canvas it drew on; `started`
    holds the arguments of each speak command left running, such as a replay.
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

    entries = list(ENTRIES)
    started = []

    def run(args, **kwargs):
        if "--queue" in args:
            return SimpleNamespace(stdout=json.dumps(QUEUE))
        _, _, count, _, offset = args
        part = entries[int(offset) : int(offset) + int(count)]
        answer = {"ok": True, "total": len(entries), "entries": part}
        return SimpleNamespace(stdout=json.dumps(answer))

    # Not a stand-in binary: speak_history gives `speak --queue` half a second, which a
    # busy computer can spend on starting a process.
    monkeypatch.setattr(
        plugin,
        "subprocess",
        SimpleNamespace(run=run, Popen=lambda args, **kwargs: started.append(args[1:])),
    )

    def drawn():
        surface = SkiaCanvas()
        canvases[-1].trigger_draw(surface)
        return surface

    yield SimpleNamespace(
        plugin=plugin,
        kit=load_plugin("trillium.utils.overlay_kit"),
        overlay=load_plugin("trillium.plugin.speak_history.speak_history_overlay"),
        entries=entries,
        started=started,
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
    clauses = [c for e in ENTRIES for c in e["text"].split(", ")]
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
    clauses = [c for e in ENTRIES for c in e["text"].split(", ")]
    return {
        letter: next(c for c in clauses if (y, c) in texts)
        for y, letter in texts
        if letter in ("a.", "b.", "c.")
    }


def speak_all(spoken, texts):
    """Make `texts` the whole history, the newest first."""
    spoken.entries[:] = [
        {**ENTRIES[0], "id": 5000 - i, "text": text} for i, text in enumerate(texts)
    ]


def readable(spoken, surface):
    """The clauses a person can read on the page: drawn inside the panel and the screen."""
    panel, screen = spoken.overlay._overlay._panel_rects[0], ui.main_screen().rect
    top, bottom = max(panel.y, 0), min(panel.y + panel.height, screen.height)
    clauses = {c for e in spoken.entries for c in e["text"].split(", ")}
    return [
        text
        for _, _, y, text, _ in surface.texts()
        if text in clauses and top <= y <= bottom
    ]


def names(surface):
    """The entry names drawn, such as bolt, from the top down."""
    return [t[:-1] for _, _, _, t, _ in surface.texts() if t[:-1] in SHAPES]


def turn_through(spoken, turn):
    """The readable clauses of this page and each one `turn` leads to, until none is new."""
    pages = [readable(spoken, spoken.drawn())]
    for _ in range(20):
        turn()
        page = readable(spoken, spoken.drawn())
        if page == pages[-1]:
            return pages
        pages.append(page)
    raise AssertionError("the pages never end")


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
    spoken.drawn()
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
    spoken.drawn()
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


def test_next_reaches_every_clause_of_long_texts_and_previous_goes_back(spoken):
    texts = [*REPORTS, REVIEW, *(e["text"] for e in ENTRIES)]
    speak_all(spoken, texts)
    talon.actions.user.speak_history_show("")

    pages = turn_through(spoken, talon.actions.user.speak_history_next)
    assert [clause for page in pages for clause in page] == [
        clause for text in texts for clause in text.split(", ")
    ]

    back = turn_through(spoken, talon.actions.user.speak_history_previous)
    assert back == pages[::-1]


def test_a_page_of_long_texts_picks_the_entries_on_it_and_no_other(spoken):
    speak_all(spoken, REPORTS)
    talon.actions.user.speak_history_show("")
    assert names(spoken.drawn()) == ["bolt", "cross", "curve", "ex"]

    talon.actions.user.speak_history_select_shape("eye")
    assert spoken.kit.HIGHLIGHT_SELECTED not in [
        paint["color"] for _, _, paint in spoken.drawn().rects()
    ]
    talon.actions.user.speak_history_replay(4)
    assert spoken.started == []

    talon.actions.user.speak_history_select_shape("ex")
    assert text_color(spoken.drawn(), "ex.") == spoken.kit.HIGHLIGHT_SELECTED
    talon.actions.user.speak_history_replay(3)
    assert spoken.started == [["--replay-id", "4997"]]


def test_a_text_taller_than_the_screen_says_where_the_rest_is(spoken):
    speak_all(spoken, [REVIEW])
    talon.actions.user.speak_history_show("")
    first = [text for _, _, _, text, _ in spoken.drawn().texts()]
    talon.actions.user.speak_history_next()
    second = [text for _, _, _, text, _ in spoken.drawn().texts()]

    assert '"next" shows the rest' in first
    assert "massage (continued)" not in first
    assert "massage (continued)" in second
    assert '"next" shows the rest' not in second


def test_a_later_page_keeps_its_text_when_something_new_is_spoken(spoken):
    speak_all(spoken, [REVIEW, *REPORTS])
    talon.actions.user.speak_history_show("")
    first = readable(spoken, spoken.drawn())
    talon.actions.user.speak_history_next()
    second = readable(spoken, spoken.drawn())
    assert second[0] != first[0]

    spoken.entries.insert(0, {**ENTRIES[1], "id": 5001})
    talon.Cron.trigger()

    assert readable(spoken, spoken.drawn()) == second
