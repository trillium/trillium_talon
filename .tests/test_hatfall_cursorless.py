"""Spoken Cursorless sentences reach the Hatfall page (TRT-110): the page's sentence box gets
the spoken words and Enter, once per phrase, and only for `cursorless.command`."""

import pytest

from trillium.plugin.hatfall import hatfall_cursorless as hf


def command(spoken_form):
    # Shape of cursorless-talon's construct_cursorless_command.
    return {
        "version": 7,
        "spokenForm": spoken_form,
        "usePrePhraseSnapshot": False,
        "action": {"name": "swapTargets", "target": {"type": "list"}},
    }


@pytest.fixture
def typed(monkeypatch):
    log = []
    monkeypatch.setattr(hf.actions, "insert", lambda text: log.append(("insert", text)))
    monkeypatch.setattr(hf.actions, "key", lambda key: log.append(("key", key)))
    monkeypatch.setattr(hf, "_phrase_count", 0)
    monkeypatch.setattr(hf, "_last_sent_phrase", 0)
    return log


@pytest.mark.parametrize(
    "sentence",
    ["swap drum with each", "take head odd and tail sun and tail urge"],
)
def test_sentence_is_typed_whole_and_sent(typed, sentence):
    hf._on_pre_phrase({})
    assert hf.send_to_page("cursorless.command", command(sentence)) == {}
    assert typed == [("insert", sentence), ("key", "enter")]


def test_two_commands_of_one_phrase_make_one_turn(typed):
    hf._on_pre_phrase({})
    hf.send_to_page("cursorless.command", command("take air and bat"))
    hf.send_to_page("cursorless.command", command("take air and bat"))
    assert typed == [("insert", "take air and bat"), ("key", "enter")]


def test_next_phrase_sends_again(typed):
    for _ in range(2):
        hf._on_pre_phrase({})
        hf.send_to_page("cursorless.command", command("take air"))
    assert typed == [("insert", "take air"), ("key", "enter")] * 2


@pytest.mark.parametrize(
    "command_id, arg",
    [
        ("workbench.action.openSettings", "@ext:pokey.cursorless "),
        ("cursorless.command", command(None)),
        ("cursorless.command", None),
    ],
)
def test_nothing_else_is_typed(typed, command_id, arg):
    hf._on_pre_phrase({})
    assert hf.send_to_page(command_id, arg) == {}
    assert typed == []


def test_context_is_only_the_hatfall_window_with_the_cursorless_tag():
    assert hf.ctx.tags == ["user.cursorless"]
    assert "win.title: /^Hatfall(" in hf.ctx.matches
