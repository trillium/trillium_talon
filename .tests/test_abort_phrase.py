"""on_phrase/abort: dropping a phrase that an action asked to abort.

Bug: both ways of asking called user.debug, which nothing defines, so the phrase still
ran and the log held an error. Talon writes print() to talon.log, which must not hold
spoken words.
"""

from types import SimpleNamespace

import pytest


class Word(str):
    """A spoken word with its time on time.perf_counter()'s clock, as Talon gives it."""

    def __new__(cls, text, start, end):
        word = super().__new__(cls, text)
        word.start, word.end = start, end
        return word


@pytest.fixture
def abort(load_plugin):
    return load_plugin("trillium.core.on_phrase.abort.abort")


@pytest.fixture
def phrase():
    words = [Word("close", 10.0, 10.4), Word("window", 10.5, 11.0)]
    return {"phrase": words, "parsed": SimpleNamespace(_sequence=["close window"])}


def assert_dropped(abort, phrase, capsys):
    assert abort.abort_update_phrase(phrase) == (True, "")
    assert phrase["phrase"] == []
    assert phrase["parsed"]._sequence == []
    logged = capsys.readouterr().out
    assert logged.startswith("Aborted phrase: ")
    assert "window" not in logged


def test_a_phrase_begun_before_the_abort_is_dropped(abort, phrase, monkeypatch, capsys):
    monkeypatch.setattr(abort.time, "perf_counter", lambda: 10.8)
    abort.Actions.abort_current_phrase()

    assert_dropped(abort, phrase, capsys)


def test_a_named_phrase_spoken_in_the_aborted_time_is_dropped(abort, phrase, capsys):
    abort.Actions.abort_specific_phrases(["close window"], 10.2, 12.0)

    assert_dropped(abort, phrase, capsys)
