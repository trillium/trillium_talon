"""'recall list two': an overlay of every firstmate herdr tab, one column per machine, from the tab caches only."""

import pytest

from plugin.recall import herdr_tabs, recall_list2, recall_overlay

TABS = [
    ("mini0", {"label": "💎 Zephyr"}),
    (None, {"label": "🧭⚓ Desk"}),
    (None, {"label": "fm-worker-3"}),
    ("mini0", {"label": "scratch"}),
    ("mini1", {"label": "💎 Mayor"}),
    ("mini0", {"label": "💎 Altar"}),
]


class _Screen:
    x, y, width, height = 0, 0, 1728, 1117

    class rect:
        x, y, left, top, width, height = 0, 0, 0, 0, 1728, 1117


@pytest.fixture
def tabs(monkeypatch):
    monkeypatch.setattr(herdr_tabs, "merge_tabs", lambda hosts=None: TABS)
    monkeypatch.setattr(herdr_tabs, "HOSTS", ["mini0", "mini1"])
    monkeypatch.setattr(
        recall_list2.ui, "main_screen", lambda: _Screen(), raising=False
    )


def test_mate_tabs_are_listed_by_machine_this_one_first(tabs):
    assert recall_list2._columns() == [
        ("this computer", ["Desk"]),
        ("mini0", ["Altar", "Zephyr"]),
        ("mini1", ["Mayor"]),
    ]


def test_the_overlay_draws_each_machine_with_its_count(tabs, mock_canvas):
    recall_list2._on_draw(mock_canvas)
    texts = [t[3] for t in mock_canvas.texts()]
    assert {
        "Firstmate tabs in herdr",
        "this computer (1)",
        "mini0 (2)",
        "mini1 (1)",
        "Zephyr",
        "Mayor",
    } <= set(texts)
    assert "scratch" not in texts and "fm-worker-3" not in texts


def test_recall_close_hides_the_list(tabs):
    recall_list2.show_list2()
    assert recall_list2._canvas is not None
    recall_overlay.hide_any()
    assert recall_list2._canvas is None
