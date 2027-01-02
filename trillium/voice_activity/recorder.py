"""Records voice activity from the hooks into the tail.

Everything here except `write_or_raise` swallows its own errors: these run inside voice
commands, sounds and key bindings, which must keep working when the tail cannot be written.
"""

import contextlib
import socket

from talon import scope, settings

from . import tail

MAC = socket.gethostname().split(".")[0]

_origin_override = None
_muted = False
_phone_probe = None
_spoken = None  # (modes, origin override) noted before the phrase's own commands ran


def enabled() -> bool:
    return bool(settings.get("user.voice_activity_enabled", True))


def directory():
    return tail.resolve_dir(settings.get("user.voice_activity_dir", ""))


def write_or_raise(kind: str, origin: str, when=None, **counts) -> None:
    """For a caller that retries: its place must not move past an unwritten event."""
    if enabled():
        tail.append(directory(), tail.event(kind, origin, MAC, when, **counts))


def write(kind: str, origin: str, when=None, **counts) -> None:
    try:
        write_or_raise(kind, origin, when, **counts)
    except Exception as ex:
        print(f"[voice_activity] could not record a {kind} event: {type(ex).__name__}")


@contextlib.contextmanager
def origin(name: str):
    """Tag what is recorded inside as coming from somewhere else than this Mac's mic."""
    global _origin_override
    before, _origin_override = _origin_override, name
    try:
        yield
    finally:
        _origin_override = before


@contextlib.contextmanager
def muted():
    """No phrase or sound is counted inside: what runs there was already counted, or was
    spoken rather than made as a sound. Sessions and key bindings still record."""
    global _muted
    before, _muted = _muted, True
    try:
        yield
    finally:
        _muted = before


def set_phone_probe(probe) -> None:
    """`probe()` is true while a phone utterance is waiting for its phrase."""
    global _phone_probe
    _phone_probe = probe


def _source():
    if _origin_override:
        return _origin_override
    return "phone" if _phone_probe and _phone_probe() else None


def before_phrase() -> None:
    # "go to sleep" or "dictation mode" has already changed the mode by post:phrase.
    global _spoken
    try:
        _spoken = (set(scope.get("mode", set())), _source())
    except Exception:
        _spoken = None


def _audio_span(words):
    """Start and end of the words' audio. None for a mimicked phrase, whose words are
    plain text with no audio timing."""
    starts = [getattr(w, "start", None) for w in words]
    ends = [getattr(w, "end", None) for w in words]
    if not starts or None in starts or None in ends:
        return None
    return starts[0], ends[-1]


def _origin_of(words, source) -> str:
    return source or ("mic" if _audio_span(words) else "mimic")


def phrase_origin(spoken) -> str:
    """Where a phrase came from: `mic`, `mimic`, or what `_source` names, such as `phone`.

    Ask before `phrase`, which forgets what `before_phrase` noted.
    """
    try:
        source = _spoken[1] if _spoken else _source()
    except Exception:
        source = None
    return _origin_of(spoken.get("phrase") or (), source)


def phrase(spoken) -> None:
    """One `post:phrase`: how many words and commands, never which."""
    global _spoken
    noted, _spoken = _spoken, None
    if _muted:
        return
    try:
        modes, source = noted or (set(scope.get("mode", set())), _source())
        parsed = spoken.get("parsed")
        words = spoken.get("phrase")
        if not parsed or not words:
            return
        start, end = _audio_span(words) or (0, 0)
        ms = max(0, round((end - start) * 1000))
        from_ = _origin_of(words, source)
        if "dictation" in modes and "command" not in modes:
            write("dictation", from_, source="talon", words=len(words), ms=ms)
        else:
            write(
                "command",
                from_,
                words=len(words),
                commands=len(parsed),
                ms=ms,
                mode="sleep" if "sleep" in modes else "command",
            )
    except Exception as ex:
        print(f"[voice_activity] could not record a phrase: {type(ex).__name__}")


def sound(name: str, did: str = "none") -> None:
    if _muted:
        return
    try:
        source = _source() or "mic"
    except Exception:
        source = "mic"
    write("sound", source, sound=name, did=did)


def button(trigger: str) -> None:
    """One key binding trigger such as `f19`, `f1:repeat` or `escape:passive`."""
    try:
        key, *flags = str(trigger).split(":")
    except Exception:
        return
    if "up" not in flags and "repeat" not in flags:
        write("button", "key", key=key, watched="passive" in flags)
