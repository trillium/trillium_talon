"""Which phrases a search or a deletion means: words, days and an app."""

import os
import re
from dataclasses import dataclass
from datetime import date, timedelta

WEEKDAYS = [
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
]
# An apostrophe ends a word, so a search for a name also finds its possessive.
_WORD = re.compile(r"[^\W_]+")
_AUDIO_END = re.compile(r"(-[A-Za-z0-9_-]{8})?\.flac$")

# What a search lists. A repeat or reverse sound copies the phrase before it into its own row,
# and a search of this history is itself a phrase, so both would only repeat other rows. A mimic
# row is a phrase a program ran, which nobody said.
_SAID = """
SELECT e.ts, e.day, 'Talon', e.app_name, e.app_bundle, p.text, NULL
  FROM events e JOIN private_text p ON p.owner = 'event' AND p.owner_id = e.id
 WHERE e.source IN ('voice', 'phone', 'legacy')
   AND NOT EXISTS (SELECT 1 FROM commands c WHERE c.event_id = e.id
                   AND c.path LIKE '%/voice_history.talon')
UNION ALL
SELECT d.ts, d.day,
       CASE d.source WHEN 'handy' THEN 'Handy' WHEN 'opensuperwhisper' THEN 'OpenSuperWhisper'
                     WHEN 'superwhisper' THEN 'SuperWhisper' ELSE d.source END,
       d.app, NULL, p.text, p.text_alt
  FROM dictations d JOIN private_text p ON p.owner = 'dictation' AND p.owner_id = d.id
UNION ALL
SELECT l.ts, l.day, 'Talon', NULL, NULL, p.text, NULL
  FROM legacy_recordings l JOIN private_text p ON p.owner = 'legacy' AND p.owner_id = l.id
"""


def plain(text):
    """Lower-case words with single spaces, so punctuation and case never hide a match."""
    return " ".join(_WORD.findall((text or "").lower()))


def audio_phrase(path):
    """What Talon heard, from the name of the audio file it saved: the phrase and a random end."""
    return _AUDIO_END.sub("", os.path.basename(path))


def ascii_part(words):
    """The longest plain run in the words: a fast first look before comparing whole words."""
    runs = re.findall(r"[a-z0-9]+", words) if words.isascii() else []
    return max(runs, key=len) if runs else ""


def days_of(when, today=None):
    """First and last day, as YYYY-MM-DD, of 'yesterday', 'monday', 'last week', '12-24' or a date."""
    today = today or date.today()
    when = when.strip().lower()
    monday = today - timedelta(days=today.weekday())
    first = today.replace(day=1)
    spans = {
        "today": (today, today),
        "yesterday": (today - timedelta(days=1),) * 2,
        "this week": (monday, today),
        "last week": (monday - timedelta(days=7), monday - timedelta(days=1)),
        "this month": (first, today),
        "last month": (
            (first - timedelta(days=1)).replace(day=1),
            first - timedelta(days=1),
        ),
    }
    if when in spans:
        start, end = spans[when]
    elif when in WEEKDAYS:
        back = (today.weekday() - WEEKDAYS.index(when)) % 7 or 7
        start = end = today - timedelta(days=back)
    elif re.fullmatch(r"\d{1,2}-\d{1,2}", when):
        month, day = map(int, when.split("-"))
        start = end = _latest(month, day, today)
    else:
        start = end = date.fromisoformat(when)
    return start.isoformat(), end.isoformat()


def _latest(month, day, today):
    """The newest such day that is not in the future; February 29 can be years back."""
    for year in range(today.year, today.year - 8, -1):
        try:
            found = date(year, month, day)
        except ValueError:
            continue
        if found <= today:
            return found
    raise ValueError("no such day")


@dataclass(frozen=True)
class Query:
    words: str = ""
    since: str = ""
    until: str = ""
    app: str = ""

    @classmethod
    def make(cls, words="", when="", since="", until="", app=""):
        if when:
            since, until = days_of(when)
        for day in (since, until):
            if day:
                date.fromisoformat(day)
        if words.strip() and not plain(words):
            # Dropping them would widen "... on Monday" to everything said on Monday.
            raise ValueError("the words to look for have no letters or numbers")
        return cls(plain(words), since or "", until or "", (app or "").strip().lower())

    def __bool__(self):
        return bool(self.words or self.since or self.until or self.app)

    def has_words(self, *texts):
        if not self.words:
            return True
        return any(f" {self.words} " in f" {plain(text)} " for text in texts if text)

    def has_day(self, day):
        return (not self.since or day >= self.since) and (
            not self.until or day <= self.until
        )

    def has_app(self, *names):
        return not self.app or any(self.app in (name or "").lower() for name in names)

    def matches(self, texts, day, apps=()):
        return self.has_day(day) and self.has_app(*apps) and self.has_words(*texts)


def search(db, query, limit=10, offset=0):
    """`(total, rows)`, newest first."""
    db.create_function("said", 2, lambda *texts: query.has_words(*texts))
    db.create_function("in_app", 2, lambda *names: query.has_app(*names))
    clauses, values = [], []
    if query.since:
        clauses.append("day >= ?")
        values.append(query.since)
    if query.until:
        clauses.append("day <= ?")
        values.append(query.until)
    if query.app:
        clauses.append("in_app(app, bundle)")
    if query.words:
        if part := ascii_part(query.words):
            clauses.append("(text LIKE ? OR text_alt LIKE ?)")
            values += [f"%{part}%"] * 2
        clauses.append("said(text, text_alt)")
    found = (
        f"WITH s(ts, day, tool, app, bundle, text, text_alt) AS ({_SAID})"
        + " SELECT {} FROM s"
        + (" WHERE " + " AND ".join(clauses) if clauses else "")
    )
    total = db.execute(found.format("count(*)"), values).fetchone()[0]
    rows = db.execute(
        found.format("ts, tool, app, coalesce(nullif(text_alt, ''), text)")
        + " ORDER BY ts DESC LIMIT ? OFFSET ?",
        [*values, limit, offset],
    )
    return total, [
        {"ts": ts, "tool": tool, "app": app or "", "text": text}
        for ts, tool, app, text in rows
    ]
