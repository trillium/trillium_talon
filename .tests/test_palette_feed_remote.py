"""How the remote view picks its buttons (`trillium/palette_feed/remote.py`).

The ask: a phone remote whose big buttons follow the app in front, taken from the
commands Talon has active for that app, for any app; every button runs the real
Talon command, and Infinitary's "choose one to four" are buttons. Rules here are real
ones: Infinitary's from `trillium_infinitary/infinitary_actions.talon`, the rest from
this repo, and the Chrome contexts' tags are what the MacBook's Talon reported.
"""

import pytest

from trillium.palette_feed.denylist import denied_by
from trillium.palette_feed.remote import (
    ContextInfo,
    RemoteCommand,
    app_context_paths,
    build_groups,
    phrases_for,
)

INFINITARY = "user.trillium_infinitary.infinitary_actions.talon"
CURSORLESS = "user.cursorless-talon.src.cursorless.talon"
CHROME = "user.trillium_talon.apps.chrome.chrome.talon"
TABS = "user.trillium_talon.core.windows_and_tabs.tabs.talon"
FIND = "user.trillium_talon.tags.find.find.talon"


@pytest.mark.parametrize(
    "rule, phrases",
    [
        ("card next", ["card next"]),
        ("card [next] new", ["card new"]),
        ("(quest | question) next", ["quest next"]),
        ("^please [<user.text>]$", ["please"]),
        ("hunt this [<user.text>]", ["hunt this"]),
        ("[show] projects all", ["projects all"]),
        ("go tab (final | last | end)", ["go tab final"]),
        (
            "choice <number_small>",
            ["choice one", "choice two", "choice three", "choice four"],
        ),
    ],
)
def test_a_button_says_the_rule_with_nothing_typed(rule, phrases):
    assert phrases_for(rule) == phrases


@pytest.mark.parametrize(
    "rule",
    [
        "hunt this <user.text>",  # needs typed text
        "go tab <number>",  # any number, not one to four
        "tab <number> until <number>",
        "tab {user.tab_action}",  # needs a list value
        "<number_small> times",  # a repeat count, not a choice
    ],
)
def test_a_rule_that_needs_a_value_gets_no_button(rule):
    assert phrases_for(rule) == []


# Chrome as the MacBook's Talon had it: (path, names the app, tags required, tags set).
CHROME_CONTEXTS = [
    ContextInfo(CHROME, True, frozenset(), frozenset({"browser", "user.tabs"})),
    ContextInfo(
        "user.trillium_talon.tags.browser.browser.talon",
        False,
        frozenset({"browser"}),
        frozenset({"user.address", "user.find", "user.navigation"}),
    ),
    ContextInfo(FIND, False, frozenset({"user.find"}), frozenset()),
    ContextInfo(TABS, False, frozenset({"user.tabs"}), frozenset()),
    # Active in every app: it names no app and needs no tag the app sets.
    ContextInfo(
        "user.trillium_talon.core.edit.edit.talon", False, frozenset(), frozenset()
    ),
    # Needs a tag that settings.talon sets, not Chrome.
    ContextInfo(
        "user.trillium_talon.trillium.plugin.repeater.repeater.talon",
        False,
        frozenset({"user.parrot_on"}),
        frozenset(),
    ),
]


def test_the_app_owns_its_contexts_and_the_ones_its_tags_bring_in():
    """Chrome sets `browser`; the browser context sets `user.find`; find follows."""
    assert app_context_paths(CHROME_CONTEXTS) == {
        CHROME,
        "user.trillium_talon.tags.browser.browser.talon",
        FIND,
        TABS,
    }


def _command(context, lineno, rule, code):
    return RemoteCommand(
        id=f"{context}:{lineno}", rule=rule, context=context, lineno=lineno, code=code
    )


def test_the_apps_own_buttons_come_first_and_smaller_tag_groups_before_bigger():
    commands = [
        _command(TABS, 4, "tab (open | new)", "app.tab_open()"),
        _command(TABS, 6, "tab next", "app.tab_next()"),
        _command(TABS, 7, "tab close", "user.tab_close_wrapper()"),
        _command(FIND, 10, "hunt next", "edit.find_next()"),
        _command(FIND, 11, "hunt previous", "edit.find_previous()"),
        _command(CHROME, 7, "profile switch", 'user.chrome_mod("shift-m")'),
    ]
    groups = build_groups(commands, {CHROME, TABS, FIND}, {CHROME}, denied_by)
    assert [g["title"] for g in groups] == ["chrome", "find", "tabs"]
    assert [g["own"] for g in groups] == [True, False, False]
    assert [b["label"] for b in groups[2]["buttons"]] == [
        "tab open",
        "tab next",
        "tab close",
    ]


def test_an_apps_own_group_stays_first_even_when_it_is_bigger():
    commands = [
        _command(
            CURSORLESS, 51, "tutorial next", "user.private_cursorless_tutorial_next()"
        ),
        _command(INFINITARY, 40, "card next", "key(cmd-shift-])"),
        _command(INFINITARY, 41, "card previous", "key(cmd-shift-[)"),
    ]
    groups = build_groups(commands, {INFINITARY, CURSORLESS}, {INFINITARY}, denied_by)
    assert [g["title"] for g in groups] == ["infinitary actions", "cursorless"]


def test_two_spoken_forms_of_one_action_share_one_set_of_buttons():
    """Infinitary's `choice` and `(choose | choosing)` run the same choice."""
    commands = [
        _command(
            INFINITARY,
            4,
            "choice <number_small>",
            "user.infinitary_choice(number_small)",
        ),
        _command(
            INFINITARY,
            5,
            "(choose | choosing) <number_small>",
            "user.infinitary_choice(number_small)",
        ),
        _command(INFINITARY, 40, "card next", "key(cmd-shift-])"),
    ]
    (group,) = build_groups(commands, {INFINITARY}, {INFINITARY}, denied_by)
    assert [b["label"] for b in group["buttons"]] == [
        "choice one",
        "choice two",
        "choice three",
        "choice four",
        "card next",
    ]
    assert {b["rule"] for b in group["buttons"][:4]} == {"choice <number_small>"}


RESTART = "user.trillium_talon.trillium.restart_talon.talon"


def test_commands_of_other_apps_and_denied_commands_get_no_button():
    """A button `/execute` would refuse is no button; the rest of Talon is not the app."""
    commands = [
        _command(CHROME, 7, "profile switch", 'user.chrome_mod("shift-m")'),
        _command(
            RESTART, 4, "^sudo (restart talon | talon restart)$", "user.restart_talon()"
        ),
        _command(
            "user.trillium_talon.core.edit.edit_command.talon",
            37,
            "copy that",
            "edit.copy()",
        ),
    ]
    groups = build_groups(commands, {CHROME, RESTART}, {CHROME}, denied_by)
    assert [b["label"] for g in groups for b in g["buttons"]] == ["profile switch"]


PRESENTATION = (
    "user.trillium_talon.trillium.presentation_files.presentation_files.talon"
)


def test_a_phrase_two_rules_of_one_action_take_carries_no_id():
    """`/execute` refuses a tap whose id names the rule Talon did not pick (409), and for
    "slide next" Talon may pick either of these two rules; both press down."""
    commands = [
        _command(PRESENTATION, 5, "slide next [<phrase>]$", 'key("down")'),
        _command(PRESENTATION, 7, "slide previous [<phrase>]$", 'key("up")'),
        _command(PRESENTATION, 9, "^[<phrase>] slide next$", 'key("down")'),
    ]
    (group,) = build_groups(commands, {PRESENTATION}, {PRESENTATION}, denied_by)
    assert [(b["label"], b["id"]) for b in group["buttons"]] == [
        ("slide next", None),
        ("slide previous", f"{PRESENTATION}:7"),
    ]
