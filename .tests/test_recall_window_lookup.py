"""plugin/recall: how the overlays find the saved windows, and when they draw again.

Intent: one draw asks macOS for every app's windows at most once, however many windows
are saved, and not at all while no window opened or closed. Each overlay used to ask
once per saved window, and with many windows a draw outlasted Talon's 2 s canvas limit
and held up every voice command behind it. A window macOS cannot measure loses only its
own label, and showing the highlighted window again draws nothing new.

talon_recall copies these files, and its own tests expect the same of the copies.
The window titles and ids are made up in the shape Talon gives them.
"""

from types import SimpleNamespace

import pytest
from talon import ui


class Unmeasurable(ui.Window):
    """A window that closed during the draw: reading its rect raises, as in Talon."""

    @property
    def rect(self):
        raise AttributeError("Could not get window rect.")

    @rect.setter
    def rect(self, _value):
        pass


class Desktop:
    def __init__(self):
        self.windows = [
            ui.Window("code", id=101),
            ui.Window("notes", id=102),
            ui.Window("mail", id=103),
        ]
        self.scans = 0

    def apps(self, background=False):
        self.scans += 1
        return [SimpleNamespace(name="WezTerm", windows=lambda: list(self.windows))]

    def send(self, event):
        for callback in ui._callbacks[event]:
            callback(self.windows[-1])


@pytest.fixture
def desktop(monkeypatch):
    desktop = Desktop()
    monkeypatch.setattr(ui, "apps", desktop.apps, raising=False)
    monkeypatch.setattr(ui, "_callbacks", {})
    return desktop


@pytest.fixture
def recall(desktop, load_plugin, talon_cron, monkeypatch):
    """Load recall files that share one list of saved windows, kept off the disk."""
    state = load_plugin("plugin.recall.recall_state")
    monkeypatch.setattr(state, "save_to_disk", lambda: None)
    state.saved_windows.clear()
    for name, wid in {"code": 101, "notes": 102, "mail": 103, "closed": None}.items():
        state.saved_windows[name] = {"id": wid, "app": "WezTerm"}
    return lambda name: load_plugin(f"plugin.recall.{name}")


@pytest.fixture(params=["labels", "status", "pills"])
def draw(request, recall, mock_canvas):
    """Draw one overlay and return the texts it put on the screen."""
    if request.param == "labels":
        on_draw = recall("recall_overlay_labels").on_draw
    elif request.param == "status":
        on_draw = recall("recall_overlay_status").on_draw_status
    else:
        module = recall("recall_overlay_draw")

        def on_draw(canvas):
            module.draw_persistent(canvas, active_window_id=101)

    def draw():
        mock_canvas.clear()
        on_draw(mock_canvas)
        return [text[3].lower() for text in mock_canvas.texts()]

    return draw


def test_draws_share_one_scan_until_a_window_opens_or_closes(desktop, draw):
    draw()
    draw()
    assert desktop.scans == 1

    desktop.send("win_open")
    draw()
    draw()
    assert desktop.scans == 2

    desktop.send("win_close")
    draw()
    assert desktop.scans == 3


def test_a_change_without_an_event_shows_after_the_background_refresh(
    desktop, draw, recall, talon_cron
):
    recall("recall_overlay_persistent")
    (refresh,) = [job for job in talon_cron._jobs if job["type"] == "interval"]
    before = draw()
    desktop.windows = desktop.windows[:1]

    talon_cron.trigger(refresh["id"])

    assert draw() != before


def test_a_window_that_cannot_be_measured_loses_only_its_own_label(
    desktop, recall, mock_canvas
):
    desktop.windows[1] = Unmeasurable("notes", id=102)

    recall("recall_overlay_labels").on_draw(mock_canvas)

    drawn = [text[3] for text in mock_canvas.texts()]
    assert drawn == ["code", "mail", "closed (not found)"]


@pytest.fixture
def border(recall, talon_cron, monkeypatch):
    """The window border, allowed as by "recall border switch", and its redraw count."""
    module = recall("recall_overlay_persistent")
    monkeypatch.setattr(module, "DISABLE_PERSISTENT_BORDERS", False)
    talon_cron.reset()  # the reload recovery the import schedules
    redraws = []
    monkeypatch.setattr(module.Canvas, "freeze", lambda canvas: redraws.append(canvas))

    def count():
        for job in [job for job in talon_cron._jobs if job["type"] == "after"]:
            talon_cron.cancel(job["id"])
            job["callback"]()
        return len(redraws)

    return module, count


def test_highlighting_the_same_window_again_redraws_only_once_it_moved(desktop, border):
    module, redraws = border
    window = desktop.windows[0]
    module.show_persistent_highlight(window, "code")
    assert redraws() == 1

    module.show_persistent_highlight(window, "code")
    assert redraws() == 1

    window.rect = ui.Rect(300, 300, 800, 600)
    module.show_persistent_highlight(window, "code")
    assert redraws() == 2

    module.show_persistent_highlight(desktop.windows[1], "notes")
    assert redraws() == 3


def test_clearing_the_highlight_redraws_once(desktop, border):
    module, redraws = border
    module.show_persistent_highlight(desktop.windows[0], "code")
    assert redraws() == 1

    module.clear_persistent_highlight()
    assert redraws() == 2

    module.clear_persistent_highlight()
    assert redraws() == 2


def test_a_saved_name_wins_over_another_windows_alias(recall, talon_actions):
    state = recall("recall_state")
    talon_actions.register_test_action(
        "user", "create_spoken_forms_from_map", lambda names, **_options: names
    )
    state.saved_windows.clear()
    state.saved_windows["mail"] = {"id": 103}
    state.saved_windows["code"] = {"id": 101, "aliases": ["mail", "editor"]}

    state.update_window_list()

    assert state.ctx.lists["self.saved_window_names"] == {
        "mail": "mail",
        "code": "code",
        "editor": "code",
    }
