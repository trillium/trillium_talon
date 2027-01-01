"""The repeater actions behind the phone remote's Repeat last and Reverse buttons.

The ask: Repeat and Reverse use the existing repeater, so they act on whatever was done
last, by voice or by tap. These drive `repeater_repeat_last`, `repeater_reverse_last` and
`repeater_status` through the repeater's own code, with only Talon's core actions and
the target actions standing in.

A later ask, after Reverse did nothing and still answered ok behind a volume command: it
runs the opposite after the volume, shift-tab and convo commands, from the button and the
cmere, and a repeat or reverse that fails says so.
"""

import json
import types
from pathlib import Path

import pytest
import talon
from talon import scope
from talon.grammar import Capture

from trillium.plugin.repeater import opposite_mappings, repeater

TALON_ACTION_NAMES = [
    line
    for line in (
        Path(__file__).parent / "fixtures/repeater/talon_actions_0.4.0-1561.txt"
    )
    .read_text()
    .splitlines()
    if not line.startswith("#")
]
KEY_CHORD = "<user.modifiers> <user.unmodified_key>"  # core/keys/keys.talon
EXCLUDED = "<user.raw_prose>"  # the first row of excluded_commands.csv


def _cmd(rule):
    """A CommandImpl as the MacBook's Talon build has it (`trigger` and `rule.rule`)."""
    return types.SimpleNamespace(trigger=rule, rule=types.SimpleNamespace(rule=rule))


@pytest.fixture
def talon_core(talon_actions, monkeypatch):
    """Talon's last-command history and a record of what the repeater ran."""
    ran = []
    history = types.SimpleNamespace(last=None, ran=ran)
    monkeypatch.setattr(repeater, "last_repeatable_cmd", None)
    monkeypatch.setattr(repeater, "last_repeatable_capture", None)
    scope.reset()
    scope.update({"mode": ["command"]})

    def last_command():
        if history.last is None:
            raise IndexError("no history")
        return history.last, None

    def recent_commands():
        return [[(history.last, None)]] if history.last else []

    talon_actions.register_test_action("user", "boolean_print", lambda *a: None)
    talon_actions.register_test_action("", "key", lambda k: ran.append(("key", k)))
    talon_actions.register_test_action("core", "last_command", last_command)
    talon_actions.register_test_action("core", "recent_commands", recent_commands)
    talon_actions.register_test_action(
        "core", "repeat_phrase", lambda n: ran.append(("repeat_phrase", n))
    )
    talon_actions.register_test_action(
        "app", "tab_previous", lambda: ran.append(("app.tab_previous",))
    )
    talon_actions.register_test_action(
        "user", "pondering_enable", lambda: ran.append(("user.pondering_enable",))
    )
    talon_actions.register_test_action(
        "user", "click_submit_now", lambda: ran.append(("user.click_submit_now",))
    )
    talon_actions.user.clear_repeat_overrides()
    # Talon loads the file through `resource.watch`, which the stubs never fire.
    monkeypatch.setattr(repeater, "excluded_commands_set", set())
    with open(repeater.EXCLUDED_COMMANDS_PATH, newline="") as handle:
        repeater.load_excluded_commands(handle)
    yield history
    talon_actions.user.clear_repeat_overrides()
    scope.reset()


def _did(history, rule, capture=None):
    """What Talon reports after `rule` ran, spoken or tapped."""
    history.last = _cmd(rule)
    repeater.last_repeatable_cmd = history.last
    repeater.last_repeatable_capture = capture


def _fail(*_args):
    raise RuntimeError("Talon could not run it")


def test_repeat_reruns_the_last_phrase(talon_core):
    _did(talon_core, "card next")
    assert talon.actions.user.repeater_status()["repeat"] == {
        "label": "card next",
        "rules": ["card next"],
    }
    talon.actions.user.repeater_repeat_last()
    assert talon_core.ran == [("repeat_phrase", 1)]


def test_repeat_does_nothing_after_an_excluded_command(talon_core):
    """Repeating through dictation would retype it; the tongue click refuses too."""
    _did(talon_core, "card next")
    talon_core.last = _cmd(EXCLUDED)
    assert talon.actions.user.repeater_status()["repeat"]["label"] == ""
    talon.actions.user.repeater_repeat_last()
    assert talon_core.ran == []


def test_reverse_runs_the_mapped_opposite(talon_core):
    _did(talon_core, "tab next")
    # The opposite's own rule, the words the mode indicator shows too.
    assert (
        talon.actions.user.repeater_status()["reverse"]["label"]
        == "tab (last | previous)"
    )
    talon.actions.user.repeater_reverse_last()
    assert talon_core.ran == [("app.tab_previous",)]


def test_reverse_with_no_opposite_relaunches_pondering_and_says_so(talon_core):
    _did(talon_core, "card next")
    assert (
        talon.actions.user.repeater_status()["reverse"]["label"] == "pondering enable"
    )
    talon.actions.user.repeater_reverse_last()
    assert talon_core.ran == [("user.pondering_enable",)]


def test_an_armed_override_wins_as_it_does_for_the_tongue_click(talon_core):
    _did(talon_core, "card next")
    talon.actions.user.set_next_repeat_action("user", "click_submit_now", [])
    assert talon.actions.user.repeater_status()["repeat"]["label"] == "click submit now"
    talon.actions.user.repeater_repeat_last()
    assert talon_core.ran == [("user.click_submit_now",)]


def test_nothing_done_yet_means_both_buttons_say_nothing(talon_core):
    status = talon.actions.user.repeater_status()
    assert status["repeat"]["label"] == status["reverse"]["label"] == ""


def test_a_button_press_is_recorded_as_a_command_not_as_a_mouth_sound(
    talon_core, talon_recordings
):
    talon_recordings.mkdir()
    _did(talon_core, "card next")
    talon.actions.user.repeater_repeat_last()
    assert not (talon_recordings / "parrot").exists()
    (line,) = (talon_recordings / "command_history.jsonl").read_text().splitlines()
    entry = json.loads(line)
    assert entry["source"] == "repeat" and entry["sound"]["name"] == "phone"


def test_the_tongue_click_still_writes_its_parrot_record(talon_core, talon_recordings):
    _did(talon_core, "card next")
    repeater.repeat_last_repeatable()
    assert len(list((talon_recordings / "parrot").glob("repeat__*.json"))) == 1


@pytest.mark.parametrize("trigger", ["button", "cmere"])
@pytest.mark.parametrize(
    "rule, said, pressed",
    [
        ("volume up", "volume up", "voldown"),
        ("volume down", "volume down", "volup"),
        ("[go] (convo | tab) next", "convo next", "ctrl-shift-tab"),
        ("[go] (convo | tab) previous", "convo previous", "ctrl-tab"),
        # How Talon's capture for a spoken "shift tab" reads.
        (KEY_CHORD, "shift tab", "tab"),
    ],
)
def test_reverse_presses_the_opposite_key(talon_core, rule, said, pressed, trigger):
    _did(talon_core, rule, Capture(said))
    if trigger == "button":
        assert talon.actions.user.repeater_reverse_last() is True
    else:
        repeater.UserActions.noise_cmere()
    assert talon_core.ran == [("key", pressed)]


def test_the_reverse_button_names_the_key_it_would_press_after_shift_tab(talon_core):
    _did(talon_core, KEY_CHORD, Capture("shift tab"))
    assert talon.actions.user.repeater_status()["reverse"]["label"] == "tab"


def test_any_other_key_chord_still_relaunches_pondering(talon_core):
    _did(talon_core, KEY_CHORD, Capture("shift f20"))
    talon.actions.user.repeater_reverse_last()
    assert talon_core.ran == [("user.pondering_enable",)]


@pytest.mark.parametrize("rule", sorted(opposite_mappings.OPPOSITES))
def test_every_mapped_opposite_is_an_action_talon_has(talon_core, talon_actions, rule):
    """Six entries named `actions.key`, which Talon does not have, and did nothing."""
    for name in TALON_ACTION_NAMES:
        namespace, _, action = name.rpartition(".")
        # `talon_core` stands in for the core and key actions, and the run's log reads the
        # microphone's name.
        if namespace in ("core", "sound", ""):
            continue
        talon_actions.register_test_action(
            namespace, action, lambda *_args, name=name: talon_core.ran.append(name)
        )
    _did(talon_core, rule)
    assert talon.actions.user.repeater_reverse_last() is True
    assert len(talon_core.ran) == 1


def test_a_failed_reverse_says_so_and_leaves_its_reason_in_the_log(
    talon_core, talon_actions, capsys
):
    talon_actions.register_test_action("", "key", _fail)
    _did(talon_core, "volume up")
    assert talon.actions.user.repeater_reverse_last() is False
    line = capsys.readouterr().out
    assert line.startswith("[repeater] ") and "Talon could not run it" in line


def test_a_failed_repeat_says_so(talon_core, talon_actions):
    talon_actions.register_test_action("core", "repeat_phrase", _fail)
    _did(talon_core, "card next")
    assert talon.actions.user.repeater_repeat_last() is False


def test_a_failed_override_says_so_and_is_not_counted_as_a_repeat(
    talon_core, talon_actions, counted_sounds
):
    talon_actions.register_test_action("user", "click_submit_now", _fail)
    _did(talon_core, "card next")
    talon.actions.user.set_next_repeat_action("user", "click_submit_now", [])
    assert talon.actions.user.repeater_repeat_last() is False
    repeater.UserActions.noise_tongue_click()
    assert counted_sounds() == [("tongue-click", "none")]


def test_navigation_restored_after_a_restart_says_so_when_it_fails(
    talon_core, talon_actions
):
    talon_actions.register_test_action("edit", "left", _fail)
    talon.actions.user.repeater_restore_state(
        {
            "trigger": "go <user.navigation_step>+",
            "display": "go left",
            "navigation_steps": [{"modifier": "left", "count": 1}],
        }
    )
    assert talon.actions.user.repeater_repeat_last() is False


def test_an_override_in_the_key_namespace_presses_that_key(talon_core):
    """`set_next_repeat_action` documents "key" as a namespace; Talon has no key.pagedown."""
    talon.actions.user.set_next_repeat_action("key", "pagedown", [])
    assert talon.actions.user.repeater_repeat_last() is True
    assert talon_core.ran == [("key", "pagedown")]
