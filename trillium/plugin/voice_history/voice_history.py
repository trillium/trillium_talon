"""`history ...` voice commands: find, copy and delete what you said. docs/voice-history.md

The search runs in a short-lived process, so Talon holds only the rows it last showed. Nothing
here prints one, since a print goes to talon.log: a failure says what failed, never the words.
"""

import json
import subprocess
import threading
from calendar import month_name
from pathlib import Path

from talon import Module, clip, cron

from . import voice_history_panel as panel

mod = Module()
mod.list("voice_history_day", desc="Days and spans to look for past phrases in")
mod.list("voice_history_month", desc="Month names, as month numbers")

SCRIPT = Path(__file__).resolve().parents[3] / ".scripts" / "voice-history"
ROWS = 10
# A delete reads gigabytes of logs and hundreds of thousands of audio file names.
TIMEOUT = 300

_asked = {"words": "", "when": "", "app": ""}
_page = 0
_total = 0
_rows = []
_searches = 0
_to_delete = None  # the counted query on screen, waiting for a yes


def _answer(request: dict) -> dict:
    try:
        ran = subprocess.run(
            ["/usr/bin/python3", "-I", str(SCRIPT), "talon"],
            input=json.dumps(request),
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
        )
        if ran.returncode == 0:
            return json.loads(ran.stdout)
        said = ran.stderr.strip().splitlines()[-1:] or [""]
        prefix = "voice-history: "
        if said[0].startswith(prefix):
            return {"error": said[0][len(prefix) :]}
        return {"error": "the search stopped; run voice-history status in a terminal"}
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return {"error": type(error).__name__}


def _ask(request: dict, then) -> None:
    def work():
        answer = _answer(request)
        cron.after("0ms", lambda: then(answer))

    threading.Thread(target=work, daemon=True).start()


def _title() -> str:
    day = _asked["when"]
    if day.count("-") == 1:
        month, number = day.split("-")
        day = f"{month_name[int(month)]} {number}"
    parts = [f"“{_asked['words']}”" if _asked["words"] else "", day]
    parts.append(f"in {_asked['app']}" if _asked["app"] else "")
    return " · ".join(part for part in parts if part) or "Everything you said"


def _show(note: str, rows=(), hint="", numbered=False, title="") -> None:
    panel.show(
        {
            "title": title or _title(),
            "note": note,
            "rows": list(rows),
            "numbered": numbered,
            "hint": hint,
        }
    )


def _phrases(n: int) -> str:
    return f"{n:,} phrase{'' if n == 1 else 's'}"


def _search() -> None:
    global _searches, _to_delete
    _searches += 1
    _to_delete = None
    mine = _searches

    def show(answer):
        global _total, _rows
        if mine != _searches:
            return  # a newer search is on its way
        if "error" in answer:
            _show(f"Nothing searched: {answer['error']}")
            return
        _total, _rows = answer["total"], answer["rows"]
        _show_rows()

    _ask({"do": "search", **_asked, "limit": ROWS, "offset": _page * ROWS}, show)


def _show_rows(note: str = "") -> None:
    if not _rows:
        _show("No phrases found", hint="history day <day> · history app <name>")
        return
    first = _page * ROWS + 1
    rows = []
    for row in _rows:
        detail = [panel.when(row["ts"]), row["tool"], row["app"]]
        rows.append((row["text"], " · ".join(part for part in detail if part)))
    last = first + len(_rows) - 1
    hints = ["history copy <number>", "history day <day>", "history app <name>"]
    if last < _total:
        hints.insert(0, "history more")
    hints.append("history delete these")
    _show(
        note or f"{first}–{last} of {_phrases(_total)}",
        rows,
        " · ".join(hints),
        numbered=True,
    )


def _places(answer: dict) -> list[tuple]:
    return [
        (place, f"{n:,} {'entry' if n == 1 else 'entries'}")
        for place, n in answer["counts"].items()
    ] + [
        (problem, "not reached, so it may still hold these")
        for problem in answer["problems"]
    ]


def _count() -> None:
    title = f"Delete {_title()}?"
    mine = _searches
    _show("Counting…", title=title)

    def show(answer):
        global _to_delete
        if mine != _searches or not panel.showing():
            return  # closed, or searching for something else, while this counted
        if "error" in answer:
            _show(f"Nothing deleted: {answer['error']}", title=title)
        elif not answer["counts"]:
            _show("Nothing to delete", _places(answer), title=title)
        else:
            _to_delete = answer["query"]
            _show(
                "This cannot be undone. It deletes from:",
                _places(answer),
                "history delete confirm · history close",
                title=title,
            )

    _ask({"do": "count", **_asked}, show)


def _delete(query: dict) -> None:
    title = f"Delete {_title()}"
    _show("Deleting…", title=title)

    def show(answer):
        if "error" in answer:
            _show(f"Not finished: {answer['error']}", title=title)
        else:
            _show("Deleted from:", _places(answer), title=title)

    _ask({"do": "delete", **query}, show)


@mod.action_class
class Actions:
    def voice_history_search(words: str):
        """Find what you said, by words in the order you said them"""
        global _page
        _asked.update(words=words, when="", app="")
        _page = 0
        _search()

    def voice_history_day(when: str):
        """Keep only one day or span, such as yesterday or 12-24"""
        global _page
        if not panel.showing():
            _asked.update(words="", app="")
        _asked["when"] = when
        _page = 0
        _search()

    def voice_history_app(name: str):
        """Keep only what you said in one app"""
        global _page
        if not panel.showing():
            _asked.update(words="", when="")
        _asked["app"] = name
        _page = 0
        _search()

    def voice_history_page(step: int):
        """Show older (1) or newer (-1) phrases"""
        global _page
        page = _page + step
        if panel.showing() and 0 <= page * ROWS < max(_total, 1):
            _page = page
            _search()

    def voice_history_copy(number: int):
        """Copy a numbered phrase"""
        if panel.showing() and _to_delete is None and 1 <= number <= len(_rows):
            clip.set_text(_rows[number - 1]["text"])
            _show_rows(f"Copied {number}")

    def voice_history_delete():
        """Count what deleting every phrase the search found would remove, and wait for a yes"""
        if panel.showing() and _rows:
            _count()

    def voice_history_delete_confirm():
        """Delete what the panel just counted"""
        global _to_delete, _rows
        query, _to_delete = _to_delete, None
        if panel.showing() and query:
            _rows = []
            _delete(query)

    def voice_history_close():
        """Close the panel"""
        panel.hide()
