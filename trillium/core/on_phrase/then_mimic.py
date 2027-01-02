"""Then-mimic — splits phrases on "then" and executes segments sequentially.

Called by the central on_phrase.py orchestrator, not self-registering.
"""

from talon import actions, cron, scope

from ...voice_activity import recorder as voice_activity

_pending_mimics: list[list[str]] = []
_pending_origin = "mimic"


def on_pre_phrase(d):
    global _pending_mimics, _pending_origin

    # Only split on "then" when command mode is active
    modes = scope.get("mode", set())
    if "command" not in modes:
        return

    # Don't split on "then" during pondering — it's normal dictation text
    tags = scope.get("tag", set())
    if "user.pondering" in tags:
        return

    words = d.get("phrase", [])
    if not words:
        return

    word_strings = [str(w) for w in words]
    if "then" not in word_strings:
        return

    # Split on "then" into segments
    segments = []
    current = []
    for w in word_strings:
        if w == "then":
            if current:
                segments.append(current)
                current = []
        else:
            current.append(w)
    if current:
        segments.append(current)

    # Need at least 2 segments for "then" to be meaningful
    if len(segments) < 2:
        return

    # A part is replayed without audio timing, so it takes the origin of the whole chain.
    _pending_origin = voice_activity.phrase_origin(d)

    # Counted here as it was spoken: post:phrase sees it emptied.
    voice_activity.phrase({"phrase": list(words), "parsed": segments})

    # Cancel the current phrase entirely — we'll mimic each segment
    d["phrase"] = []
    if "parsed" in d:
        d["parsed"]._sequence = []

    _pending_mimics = segments


def on_post_phrase(_):
    global _pending_mimics
    segments = _pending_mimics
    _pending_mimics = []
    if segments:
        _run_segment(0, segments, _pending_origin)


def _run_segment(idx, segments, origin):
    if idx >= len(segments):
        return
    words = segments[idx]
    try:
        with voice_activity.muted(), voice_activity.origin(origin):
            actions.mimic(" ".join(words))
    except Exception as e:
        # Talon's parse error quotes the phrase, so only the error's type is logged.
        print(
            f"[then] stopped at part {idx + 1} of {len(segments)}: {type(e).__name__}"
        )
        return
    if idx + 1 < len(segments):
        cron.after("10ms", lambda: _run_segment(idx + 1, segments, origin))
