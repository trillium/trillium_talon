"""Sudo and keychain prompt grantor: the consent rules, with no Talon import.

The detector (trillium/sudo_prompt) reports each open prompt. For each one the
grantor makes an offer. Nothing is typed until the captain consents to that one
offer, by voice or by clicking Grant. One consent answers one prompt once:
another prompt, or another try at the same prompt, needs another consent.

A consent counts only for the prompt the panel has shown for a second
(MIN_SHOWN_SECONDS). A click carries the prompt it was drawn for; a spoken
grant needs "prompt grant" said on its own, once (SpokenPhrase), so Talon's
repeat commands never grant.

On consent the grantor, in this order:
  1. checks the prompt is still the one offered (same key, same open time);
  2. checks the keys would land in that prompt (focus); if not, it stops here
     and never reads the password;
  3. opens the saved password, sealed by this Mac's Secure Enclave: macOS asks
     for the captain's Touch ID, Apple Watch or login password first, and a
     cancel types nothing;
  4. checks the focus again, since the Touch ID window can take it;
  5. types it with native key presses and presses Return;
  6. watches whether the prompt closes or stays open. A closed prompt is
     recorded as closed, not as accepted: a cancel closes it too.

The password never goes into a record, a message, an exception text or the
screen. Records name the prompt, never what was typed.

Pure: the Talon wiring (sudo_grantor.py) passes in the focus check, the
password store, the typist and the recorder.
"""

import time

# Prompt kinds a typed password can answer. A Touch ID prompt with no password
# field can only be answered by the captain's finger.
GRANTABLE_KINDS = {
    "terminal_sudo",
    "admin_change",
    "keychain_item",
    "keychain_key",
    "keychain_unlock",
    "unknown",
}

MAX_TRIES = 3  # typed tries per prompt, each with its own consent
RESULT_WAIT_SECONDS = (
    4.0  # how long a prompt may stay open after Return before it counts as still open
)
MIN_SHOWN_SECONDS = 1.0  # a grant, spoken or clicked, applies only to a prompt the panel has shown this long
SPOKEN_GRANT = ("prompt", "grant")  # the words of a voice grant, said on their own

# Report fields a record may carry. Never the typed text.
SAFE_FIELDS = (
    "kind",
    "label",
    "asker",
    "asks_for",
    "program",
    "program_pid",
    "pid",
    "tty",
    "terminal_app",
    "window_title",
    "source",
)


class SpokenPhrase:
    """The phrase being spoken now, so one utterance of "prompt grant" grants once.

    Talon's repeats run the last command again without new words: a parrot
    tongue click runs between phrases, and "twice", "repeat that" or an
    ordinal run inside a phrase of their own words. sudo_grantor.py calls
    begin from a pre:phrase hook and end from post:phrase; take succeeds once
    per phrase, and only for a phrase whose words are exactly the grant."""

    def __init__(self):
        self._words = None
        self._used = False

    def begin(self, words):
        self._words = tuple(str(w).lower() for w in words)
        self._used = False

    def end(self):
        self._words = None

    def take(self, expected=SPOKEN_GRANT):
        if self._words != tuple(expected) or self._used:
            return False
        self._used = True
        return True


class SecretUnavailable(Exception):
    """The saved password could not be opened: the captain did not approve, or the
    store failed. Its reason is a fixed text, never the password."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class FocusResult:
    """Where the keys would go. ok False means: type nothing, say reason."""

    def __init__(self, ok, reason="", target=None):
        self.ok = ok
        self.reason = reason
        self.target = target


class TypeResult:
    """What typing did. received: True or False when the field's character
    count could be read, None when it cannot be (a terminal). returned: whether
    Return was pressed. stopped: why typing stopped early, or ""."""

    def __init__(self, received=None, returned=False, stopped=""):
        self.received = received
        self.returned = returned
        self.stopped = stopped


class Offer:
    def __init__(self, key, rep):
        self.key = key
        self.rep = dict(rep)
        self.opened = rep.get("opened")
        self.grantable = rep.get("kind") in GRANTABLE_KINDS
        self.state = "waiting" if self.grantable else "finger_only"
        self.message = (
            "" if self.grantable else "Only your finger can answer this prompt."
        )
        self.tries = 0
        self.sent_at = None
        self.dismissed = False


def safe_view(rep):
    return {k: rep[k] for k in SAFE_FIELDS if rep.get(k) not in (None, "", [])}


def describe(rep):
    """One line for the panel: the prompt, who asks and what for."""
    who = (
        rep.get("asker") or (rep.get("program") or "").rsplit("/", 1)[-1] or "A program"
    )
    return f"{rep.get('label', 'Prompt')}: {who} asks for {rep.get('asks_for') or 'your approval'}"


class Grantor:
    """Offers, consent and results. All side effects come in as functions:

    focus(rep) -> FocusResult           may move focus into the prompt; never types
    load_secret() -> str | None         the saved password, or None when none is saved;
                                        raises SecretUnavailable when it cannot be opened
    type_secret(secret, target) -> TypeResult
    record(event, offer, message)       writes a record; gets no secret
    now() -> float                      monotonic seconds
    """

    def __init__(self, focus, load_secret, type_secret, record, now=time.monotonic):
        self._focus = focus
        self._load_secret = load_secret
        self._type_secret = type_secret
        self._record = record
        self._now = now
        self.offers = {}  # key -> Offer, for prompts open now
        self.shown = None  # (key, open time, when the panel first drew it), or None

    # ── offers follow the detector ──

    def sync(self, open_reports):
        """open_reports: the detector's open prompts. Returns True when anything changed."""
        changed = False
        current = {}
        for rep in open_reports:
            key = _key_of(rep)
            if key:
                current[key] = rep
        for key in list(self.offers):
            offer = self.offers[key]
            rep = current.get(key)
            if rep is not None and rep.get("opened") == offer.opened:
                continue
            del self.offers[key]
            if offer.state == "sent":
                offer.state = "closed"
                offer.message = "The detector no longer reports this prompt; the password was typed into it."
                self._record("closed_after_typing", offer, offer.message)
            else:
                self._record(
                    "withdrawn", offer, "The detector no longer reports this prompt."
                )
            changed = True
        for key, rep in current.items():
            if key in self.offers:
                continue
            offer = Offer(key, rep)
            self.offers[key] = offer
            self._record("offered", offer, offer.message)
            changed = True
        now = self._now()
        for offer in self.offers.values():
            if offer.state == "sent" and now - offer.sent_at >= RESULT_WAIT_SECONDS:
                offer.state = "still_open"
                offer.message = "The prompt is still open after Return: a wrong password, or the keys did not arrive."
                self._record("still_open", offer, offer.message)
                changed = True
        return changed

    def current(self):
        """The newest offer not dismissed, or None."""
        live = [o for o in self.offers.values() if not o.dismissed]
        if not live:
            return None
        return max(live, key=lambda o: o.opened or 0)

    # ── consent ──

    def mark_shown(self, offer):
        """The panel drew this offer (None: it shows none); remember when it first drew it."""
        if offer is None:
            self.shown = None
        elif self.shown is None or self.shown[:2] != (offer.key, offer.opened):
            self.shown = (offer.key, offer.opened, self._now())

    def consent(self, key=None, opened=None, phrase=None):
        """The captain's consent, from a click or a voice. A click on Grant carries the
        key and open time of the offer it was drawn for. A spoken grant passes the
        SpokenPhrase and answers the offer the panel shows. Either way that offer must
        be the one the panel shows, shown for MIN_SHOWN_SECONDS, so a prompt that just
        took the panel's place is never answered. Returns (typed, message)."""
        shown = self.shown
        if phrase is not None:
            if not phrase.take():
                return self._not_consent(
                    shown,
                    "Nothing typed: say “prompt grant” on its own; a repeat does not count.",
                )
            if shown is None:
                return False, "Nothing typed: no prompt is shown."
            key, opened = shown[:2]
        if shown is None:
            return False, "Nothing typed: no prompt is shown."
        if tuple(shown[:2]) != (key, opened):
            return self._not_consent(
                shown, "Nothing typed: the panel changed to another prompt."
            )
        if self._now() - shown[2] < MIN_SHOWN_SECONDS:
            return self._not_consent(
                shown,
                "Nothing typed: the panel showed this prompt less than a second ago.",
            )
        return self.grant(key, opened)

    def _not_consent(self, shown, message):
        offer = self.offers.get(shown[0]) if shown else None
        if offer is not None:
            self._record("not_consent", offer, message)
        return False, message

    def grant(self, key=None, opened=None):
        """The captain consented to one offer: the one with this key and open
        time, as the panel showed it (the current one when key is None).
        Returns (typed, message)."""
        offer = self.offers.get(key) if key else self.current()
        if offer is None:
            return False, "No prompt is waiting for a grant."
        if opened is not None and offer.opened != opened:
            return (
                False,
                "Nothing typed: the prompt you granted closed and another opened in its place.",
            )
        if not offer.grantable:
            return False, offer.message
        if offer.state in ("typing", "sent"):
            return (
                False,
                "The password was already typed into this prompt; waiting for it to close.",
            )
        if offer.tries >= MAX_TRIES:
            offer.message = (
                f"Stopped after {MAX_TRIES} tries on this prompt. Answer it yourself."
            )
            self._record("refused", offer, offer.message)
            return False, offer.message
        self._record("consent", offer, "")
        focus = self._focus(offer.rep)
        if not focus.ok:
            return self._refuse(offer, f"Nothing typed: {focus.reason}")
        try:
            secret = self._load_secret()
        except SecretUnavailable as e:
            return self._refuse(offer, f"Nothing typed: {e.reason}.")
        if not secret:
            return self._refuse(
                offer,
                "Nothing typed: no password is saved. Say “grantor password save”.",
            )
        # The Touch ID window can take the focus: check it again before any key.
        focus = self._focus(offer.rep)
        if not focus.ok:
            secret = None
            return self._refuse(offer, f"Nothing typed: after Touch ID, {focus.reason}")
        offer.state = "typing"
        offer.tries += 1
        try:
            result = self._type_secret(secret, focus.target)
        except Exception:
            result = None
        finally:
            secret = None
        if result is None:
            offer.state = "failed"
            offer.message = "Typing failed. Details are withheld because they could hold the password."
            self._record("failed", offer, offer.message)
            return False, offer.message
        if result.stopped:
            offer.state = "failed"
            offer.message = f"Typing stopped: {result.stopped}. Return was not pressed."
            self._record("failed", offer, offer.message)
            return False, offer.message
        if result.received is False:
            offer.state = "ignored"
            offer.message = "The prompt's password field received no characters, so Return was not pressed."
            self._record("ignored", offer, offer.message)
            return False, offer.message
        if not result.returned:
            offer.state = "failed"
            offer.message = "Return was not pressed."
            self._record("failed", offer, offer.message)
            return False, offer.message
        offer.state = "sent"
        offer.sent_at = self._now()
        offer.message = (
            "Password typed and Return pressed; waiting for the prompt to close."
        )
        self._record("typed", offer, offer.message)
        return True, offer.message

    def _refuse(self, offer, message):
        offer.state = "refused"
        offer.message = message
        self._record("refused", offer, message)
        return False, message

    def dismiss(self, key=None):
        """Hide the offer. The prompt itself is left alone."""
        offer = self.offers.get(key) if key else self.current()
        if offer is None:
            return False
        offer.dismissed = True
        self._record("dismissed", offer, "")
        return True


def field_check(count, expected):
    """Why Return must not be pressed in a password window, or "" when the
    field's character count is exactly expected (0 before typing, the
    password's length after). Never names the count."""
    if count is None:
        return "the password field's character count cannot be read"
    if count != expected:
        if expected:
            return "the password field does not hold exactly the typed characters"
        return "the password field could not be emptied before typing"
    return ""


def _key_of(rep):
    """The detector's key for a report: sudo:<pid> or window:<pid>:<window id>."""
    if rep.get("key"):
        return rep["key"]
    if rep.get("kind") == "terminal_sudo" and rep.get("pid"):
        return f"sudo:{rep['pid']}"
    return ""
