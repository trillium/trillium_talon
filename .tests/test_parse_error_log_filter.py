"""The words of a phrase Talon cannot parse stay out of talon.log.

Source: a privacy fix. Talon logs "failed to parse phrase: [the spoken words]" for speech
no command matches, and talon.log is a plain text file.
"""

import importlib
import io
import logging

import pytest

FILTER = "trillium.core.parse_error_log_filter"
ERROR = "failed to parse phrase: ['transfer', \"dana's\", 'left ] bracket', 'dollars']"
CLEANED = "failed to parse phrase: [spoken words not logged]"

# As Talon 0.4.0-1561 logged it on a Mac: one record, its traceback inside the message.
CALLBACK_ERROR = """cb error topic="phrase" cb=SpeechSystem.engine_event
     3: -------------------------------------# [stack splice]
     2:      talon/scripting/dispatch.py:132 | # 'phrase' main:SpeechSystem.engine_event()
     1: talon/scripting/speech_system.py:445 |
talon.engines.EngineError: {error}"""


class EngineError(Exception):
    pass


@pytest.fixture
def handler(load_plugin):
    """A log handler set up as Talon's own are, in place before the filter loads."""
    handler = logging.StreamHandler(io.StringIO())
    handler.setFormatter(logging.Formatter("%(message)s"))
    root = logging.getLogger()
    root.addHandler(handler)
    load_plugin(FILTER)
    yield handler
    for each in root.handlers:
        for added in [f for f in each.filters if type(f).__module__.endswith(FILTER)]:
            each.removeFilter(added)
    root.removeHandler(handler)


@pytest.fixture
def log(handler):
    """Call it for everything the handler wrote so far."""
    return handler.stream.getvalue


def test_talons_own_error_keeps_its_traceback_and_loses_the_words(log):
    logging.error(CALLBACK_ERROR.format(error=ERROR))

    assert log() == CALLBACK_ERROR.format(error=CLEANED) + "\n"


def test_an_error_passed_as_an_argument_by_another_logger(log):
    logging.getLogger("some_plugin").warning("%s gave up: %s", "then", ERROR)

    assert log() == f"then gave up: {CLEANED}\n"


def test_a_plugin_that_logs_the_exception_it_caught(log):
    try:
        try:
            raise EngineError(ERROR)
        except EngineError as error:
            raise RuntimeError("the chain stopped") from error
    except RuntimeError:
        logging.getLogger("some_plugin").exception("could not run it")

    lines = log().splitlines()
    assert lines[:2] == ["could not run it", "Traceback (most recent call last):"]
    assert [line for line in lines if "EngineError: " in line] == [
        f"{EngineError.__module__}.EngineError: {CLEANED}"
    ]
    assert lines[-1] == "RuntimeError: the chain stopped"


def test_other_errors_are_written_as_they_were(log):
    # A line from a Talon boot log; the startup check reads the names in it.
    name = "user.trillium_talon.lang.rust.code_macro_like.talon-list"
    line = f'Failed to parse value in "{name}" for "macro rules"'
    logging.error(line)
    try:
        raise ValueError("no such window")
    except ValueError:
        logging.exception("focus failed")

    written = log()
    assert written.startswith(f"{line}\nfocus failed\nTraceback")
    assert written.endswith("ValueError: no such window\n")


def test_a_log_call_with_wrong_arguments_does_not_stop_its_caller(
    handler, log, monkeypatch
):
    # Pytest's own handler raises for such a call, which Talon's do not.
    monkeypatch.setattr(logging.getLogger(), "handlers", [handler])

    logging.error("%d windows", "two")
    logging.error("next")

    assert log() == "next\n"


def test_reloading_the_file_replaces_the_filter(handler, log, load_plugin):
    importlib.reload(load_plugin(FILTER))
    logging.error(ERROR)

    assert len(handler.filters) == 1
    assert log() == f"{CLEANED}\n"
