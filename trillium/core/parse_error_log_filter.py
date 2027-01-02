"""Keep the spoken words of Talon's parse error out of talon.log.

When no command matches a phrase, Talon raises `EngineError("failed to parse phrase:
['the', 'spoken', 'words']")` and logs it with its traceback. A filter on its log handlers
removes the words and keeps the rest.
"""

import logging
import re

# To the end of the line: the words are a printed list, which never spans lines, and a
# word can itself hold a bracket or a quote.
_WORDS = re.compile(r"(failed to parse phrase:).*", re.IGNORECASE)


def without_words(text: str) -> str:
    return _WORDS.sub(r"\1 [spoken words not logged]", text)


class ParseErrorFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            # Logging reports a call with wrong arguments itself, when it writes the
            # record. Raised here, the error would reach the code that logged.
            return True
        if record.exc_info:
            trace = logging.Formatter().formatException(record.exc_info)
            if _WORDS.search(trace):
                # A handler may format exc_info itself, so the traceback moves into the
                # message, where logging's own formatter would have put it.
                message = f"{message}\n{trace}"
                record.exc_info = record.exc_text = None
        if _WORDS.search(message):
            record.msg, record.args = without_words(message), ()
        return True


def install() -> None:
    """Filter what Talon's log handlers write.

    On the handlers, because a filter on the root logger misses records that come from
    other loggers. Talon runs this file again when it changes and cannot undo the last
    run, so the filter that run added is found by name and replaced.
    """
    for handler in logging.getLogger().handlers:
        previous = [
            f for f in handler.filters if type(f).__name__ == ParseErrorFilter.__name__
        ]
        handler.addFilter(ParseErrorFilter())
        for old in previous:
            handler.removeFilter(old)


install()
