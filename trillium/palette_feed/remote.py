"""Pick the remote view's buttons from the commands Talon has active for the app in front.

No Talon imports: `palette_feed.TalonBackend.remote` reduces the live registry to
`ContextInfo` and `RemoteCommand` values and this module does the choosing.

Which commands get a button:
1. A context is the app's own when its match names the app or what it shows: a
   non-negated `app`, `app.*`, `win.*` or `browser.*` key.
2. The tags those contexts set (`ctx.tags`) are the app's tags, and so are the tags
   set by any active context that requires one of them, until nothing new is added.
   Chrome sets `browser`, and the browser context sets `user.find`, so find commands
   count as Chrome's.
3. Every winning command from those contexts is a candidate. A candidate becomes a
   button only when one phrase can run it with nothing typed: optional parts are
   dropped, the first alternative is taken, and a lone `<number_small>` becomes the
   buttons for one to four. Rules that need text, a list value or any other capture
   stay on the search page.
4. Two commands of one context with the same action script share one button (the
   first in the file), and the denylist removes any phrase `/execute` would refuse.
   A button's `id` is the one `/commands` serves, so `/execute` checks the tap runs that
   rule; it is None only where two such rules take the same phrase.
"""

import hashlib
import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

# Scope keys that describe the app in front: the app itself, its window, or the page a
# browser shows. `code.language`, `mode`, `os` and `tag` are not the app.
APP_KEY_ROOTS = frozenset({"app", "win", "browser"})
# Spoken forms the `<number_small>` capture accepts (core/numbers/numbers.py).
NUMBER_WORDS = ("one", "two", "three", "four")
NUMBER_CAPTURES = frozenset({"number_small", "user.number_small"})
# Bounds the response; Chrome on the MacBook has about 125.
MAX_BUTTONS = 240

_TOKEN = re.compile(r"\{[\w.]+\}|<[\w.]+>|[()\[\]|+*^$]|[^\s()\[\]|+*^${}<>]+")
_NUMBER = object()


class RepeaterDenied(Exception):
    """The repeater would run a rule the denylist blocks."""


class RepeaterFailed(Exception):
    """The repeater had something to act on and it did not run. `str()` is its label."""


class RepeaterUnavailable(Exception):
    """This host's Talon has no `user.repeater_status` action (the repeater is not loaded)."""


@dataclass(frozen=True)
class ContextInfo:
    """One active Talon context, reduced to what decides whether it belongs to the app."""

    path: str
    names_app: bool
    requires_tags: frozenset
    sets_tags: frozenset


@dataclass(frozen=True)
class RemoteCommand:
    """One winning command. `id` is the same id `/commands` serves for it."""

    id: str
    rule: str
    context: str
    lineno: int
    code: str = ""


def is_app_key(key: str) -> bool:
    return key.split(".", 1)[0] in APP_KEY_ROOTS


def app_context_paths(contexts: Iterable[ContextInfo]) -> set[str]:
    """Paths of the contexts that are active because of the app in front."""
    contexts = list(contexts)
    chosen = {c.path for c in contexts if c.names_app}
    tags: set = set()
    for c in contexts:
        if c.path in chosen:
            tags |= c.sets_tags
    grew = True
    while grew:
        grew = False
        for c in contexts:
            if c.path not in chosen and c.requires_tags & tags:
                chosen.add(c.path)
                tags |= c.sets_tags
                grew = True
    return chosen


def _parse(tokens: list[str], at: int, closer: str | None) -> tuple[list, int]:
    """Alternatives (each a list of nodes) up to `closer`; returns the index after it."""
    alternatives: list[list] = [[]]
    while at < len(tokens):
        tok = tokens[at]
        at += 1
        if tok == closer:
            return alternatives, at
        if tok == "|":
            alternatives.append([])
            continue
        if tok in ("^", "$"):
            continue
        if tok in ("(", "["):
            inner, at = _parse(tokens, at, ")" if tok == "(" else "]")
            node = ("alt" if tok == "(" else "opt", inner)
        elif tok in (")", "]"):
            raise ValueError(f"unbalanced {tok}")
        elif tok.startswith("{"):
            node = ("list", tok[1:-1])
        elif tok.startswith("<"):
            node = ("capture", tok[1:-1])
        elif tok in ("+", "*"):
            if not alternatives[-1]:
                raise ValueError(f"{tok} with nothing before it")
            if tok == "*":
                alternatives[-1].pop()
            continue
        else:
            node = ("word", tok)
        alternatives[-1].append(node)
    if closer is not None:
        raise ValueError(f"missing {closer}")
    return alternatives, at


def _words(sequence: list) -> list | None:
    """The words one utterance of `sequence` needs; `_NUMBER` marks a number slot."""
    out: list = []
    for kind, value in sequence:
        if kind == "word":
            out.append(value)
        elif kind == "opt":
            continue
        elif kind == "alt":
            picked = _first_sayable(value)
            if picked is None:
                return None
            out.extend(picked)
        elif kind == "capture" and value in NUMBER_CAPTURES:
            out.append(_NUMBER)
        else:
            return None
    return out


def _first_sayable(alternatives: list) -> list | None:
    for sequence in alternatives:
        words = _words(sequence)
        if words:
            return words
    return None


def phrases_for(rule: str) -> list[str]:
    """Phrases that run `rule` with nothing typed, or [] when it needs a value."""
    try:
        alternatives, _ = _parse(_TOKEN.findall(rule), 0, None)
    except ValueError:
        return []
    words = _first_sayable(alternatives)
    if not words:
        return []
    slots = words.count(_NUMBER)
    if slots == 0:
        return [" ".join(words)]
    if slots > 1 or words[0] is _NUMBER:
        # A rule that starts with a number is a repeat count ("<number_small> times"),
        # not a choice, and two numbers would multiply the buttons.
        return []
    return [
        " ".join(number if w is _NUMBER else w for w in words)
        for number in NUMBER_WORDS
    ]


def group_title(context: str) -> str:
    """`user.trillium_infinitary.infinitary_actions.talon` -> `infinitary actions`."""
    name = context.removesuffix(".talon")
    return name.rsplit(".", 1)[-1].replace("_", " ")


def _buttons(commands: list[RemoteCommand], denied: Callable[[str], object]) -> list:
    buttons: list[dict] = []
    kept: dict[str, dict] = {}  # action script -> the first command's buttons by phrase
    for command in sorted(commands, key=lambda c: (c.lineno, c.rule)):
        phrases = phrases_for(command.rule)
        if not phrases or denied(command.rule):
            continue
        if command.code and command.code in kept:
            # Its sibling with the same script already has buttons. Where both rules
            # take the same phrase (`slide next [<phrase>]$` and `^[<phrase>] slide
            # next$`), Talon may pick either, so that button sends no id: `/execute`
            # would refuse the other rule as a mismatch though it runs the same script.
            for phrase in phrases:
                if phrase in kept[command.code]:
                    kept[command.code][phrase]["id"] = None
            continue
        made = {
            phrase: {
                "label": phrase,
                "phrase": phrase,
                "id": command.id,
                "rule": command.rule,
            }
            for phrase in phrases
            if not denied(phrase)
        }
        if command.code:
            kept[command.code] = made
        buttons.extend(made.values())
    return buttons


def build_groups(
    commands: Iterable[RemoteCommand],
    app_paths: set[str],
    named_app: set[str],
    denied: Callable[[str], object],
    limit: int = MAX_BUTTONS,
) -> list[dict]:
    """Buttons grouped by the file they come from.

    The app's own files come first, in path order. The files its tags bring in follow,
    smallest first: a big library hung off a tag (Rango off `browser`, Cursorless off
    `user.cursorless`) sinks below the few commands that tag is for. `own` marks the
    app's own files. Past `limit` buttons the rest are left out.
    """
    by_context: dict[str, list[RemoteCommand]] = {}
    for command in commands:
        if command.context in app_paths:
            by_context.setdefault(command.context, []).append(command)
    groups = []
    for path, members in by_context.items():
        buttons = _buttons(members, denied)
        if buttons:
            groups.append(
                {
                    "title": group_title(path),
                    "context": path,
                    "own": path in named_app,
                    "buttons": buttons,
                }
            )
    groups.sort(
        key=lambda g: (
            not g["own"],
            0 if g["own"] else len(g["buttons"]),
            g["context"],
        )
    )
    kept: list[dict] = []
    room = limit
    for group in groups:
        if room <= 0:
            break
        kept.append({**group, "buttons": group["buttons"][:room]})
        room -= len(kept[-1]["buttons"])
    return kept


def remote_payload(
    app: Mapping[str, Any],
    groups: list[dict],
    repeater_status: Mapping[str, Any] | None,
) -> dict:
    """The `GET /remote` body. `repeater` is None on a host with no repeater."""
    repeater = None
    if repeater_status is not None:
        repeater = {
            kind: str((repeater_status.get(kind) or {}).get("label", ""))
            for kind in ("repeat", "reverse")
        }
    body = {
        "app": {"name": app.get("name", ""), "bundle": app.get("bundle", "")},
        "count": sum(len(group["buttons"]) for group in groups),
        "groups": groups,
        "repeater": repeater,
    }
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {"rev": hashlib.sha1(encoded).hexdigest()[:16], **body}
