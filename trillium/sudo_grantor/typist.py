"""Type the password into a prompt with native key presses, then press Return.

Keys go through talon.ctrl.key_press, one per character, straight from Talon's
process. They do not go through Talon actions (actions.insert, actions.key),
so no action history, hook or paste override ever sees them, and nothing
touches the clipboard.

Before each key it checks the focus is still where focus_live put it, and
stops (without Return) when it moved. In a terminal that means the sudo
still waits, its terminal is in front and the terminal's focused tab is on
the sudo's tty (focus_live.terminal_recheck). In a password window it reads the
field's character count (never its value): the field must be empty before
typing and hold exactly the password's length after, or Return is not
pressed. A count it cannot read also stops it.

Errors carry no text from the password: every exception while typing becomes
TypingFailed with no message.

One character needs its own path: Talon's key-name parser reads "-" as the
modifier separator and has no other name for it ("minus" is refused too), so
"-" goes out as a Quartz key event with the layout's key code for "-", the
same kind of event key_press sends.
"""

import ctypes
import time

from talon import ctrl

from . import focus_live
from .grant_core import TypeResult, field_check

KEY_GAP_SECONDS = 0.012
_ALPHA_SHIFT = 0x00010000  # kCGEventFlagMaskAlphaShift: Caps Lock


class TypingFailed(Exception):
    """Typing failed. Deliberately carries no message."""


_RAW = "-"  # characters key_press cannot name; posted as Quartz key events
_HID_TAP = 0  # kCGHIDEventTap
_cg = None


def _quartz():
    global _cg
    if _cg is None:
        cg = ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
        )
        cg.CGEventCreateKeyboardEvent.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint16,
            ctypes.c_bool,
        ]
        cg.CGEventCreateKeyboardEvent.restype = ctypes.c_void_p
        cg.CGEventSetFlags.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
        cg.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
        cg.CGEventPostToPid.argtypes = [ctypes.c_int32, ctypes.c_void_p]
        cg.CFRelease.argtypes = [ctypes.c_void_p]
        _cg = cg
    return _cg


def _mac_ctrl():
    from talon.mac import (
        ctrl as mac_ctrl,  # imported here so the typing loop loads off a Mac, in tests
    )

    return mac_ctrl


def _key(ch):
    """Talon's key for one character, or an exception when it has none."""
    return _mac_ctrl().keycode(ch) if ch in _RAW else _mac_ctrl().parse_key(ch)


def untypeable(secret):
    """1-based positions of characters that no plain key press types on this keyboard layout."""
    bad = []
    for i, ch in enumerate(secret, 1):
        try:
            k = _key(ch)
            if k.dead or (ch in _RAW and k.flags):
                bad.append(i)
        except Exception:
            bad.append(i)
    return bad


def caps_lock_on():
    try:
        cg = ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
        )
        cg.CGEventSourceFlagsState.argtypes = [ctypes.c_int32]
        cg.CGEventSourceFlagsState.restype = ctypes.c_uint64
        return bool(
            cg.CGEventSourceFlagsState(1) & _ALPHA_SHIFT
        )  # kCGEventSourceStateHIDSystemState
    except Exception:
        return False


def _press(ch, app):
    try:
        if ch in _RAW:
            _post_raw(_mac_ctrl().keycode(ch).code, app)
        elif app is not None:
            ctrl.key_press(ch, app=app)
        else:
            ctrl.key_press(ch)
    except Exception:
        raise TypingFailed() from None


def _post_raw(code, app):
    """One unmodified key, down then up, as Quartz keyboard events."""
    cg = _quartz()
    for down in (True, False):
        ev = cg.CGEventCreateKeyboardEvent(None, code, down)
        if not ev:
            raise TypingFailed()
        try:
            cg.CGEventSetFlags(
                ev, 0
            )  # no Shift or other modifier held over from the keyboard
            if app is not None:
                cg.CGEventPostToPid(app.pid, ev)
            else:
                cg.CGEventPost(_HID_TAP, ev)
        finally:
            cg.CFRelease(ev)


def _count(field):
    try:
        n = field.get("AXNumberOfCharacters")
    except Exception:
        return None
    return n if isinstance(n, int) else None


def type_secret(secret, target, post_to_app=False):
    """Type secret into target (from focus_live) and press Return. Returns TypeResult."""
    if untypeable(secret):
        return TypeResult(
            stopped="the saved password has a character a key press cannot type"
        )
    if caps_lock_on():
        return TypeResult(stopped="Caps Lock is on")
    app = target.get("app") if post_to_app else None
    if target["kind"] == "terminal":
        return _type_terminal(secret, target, app)
    return _type_window(secret, target, app)


def _type_terminal(secret, target, app):
    # Before every key, and before Return: the sudo still waits, its terminal
    # is in front, and the terminal's focused tab is on the sudo's tty.
    why = focus_live.terminal_recheck(target)
    if why:
        return TypeResult(stopped=why)
    try:
        # Clear what an earlier stopped try left at the prompt (the tty's kill-line key).
        if app is not None:
            ctrl.key_press("u", ctrl=True, app=app)
        else:
            ctrl.key_press("u", ctrl=True)
    except Exception:
        raise TypingFailed() from None
    for ch in secret:
        why = focus_live.terminal_recheck(target)
        if why:
            return TypeResult(stopped=f"while typing, {why}")
        _press(ch, app)
        time.sleep(KEY_GAP_SECONDS)
    why = focus_live.terminal_recheck(target)
    if why:
        return TypeResult(stopped=f"before Return, {why}")
    _press_return(app)
    return TypeResult(received=None, returned=True)


def _type_window(secret, target, app):
    field, wid = target["field"], target["window_id"]
    before = _count(field)
    if before:
        # A field left with characters from an earlier try: clear it first.
        if not focus_live.focused_on(field, wid):
            return TypeResult(
                stopped="the focus left the prompt's password field before typing"
            )
        try:
            ctrl.key_press("a", super=True)
            ctrl.key_press("backspace")
        except Exception:
            raise TypingFailed() from None
        time.sleep(0.1)
        before = _count(field)
    why = field_check(before, 0)
    if why:
        return TypeResult(stopped=why)
    for ch in secret:
        if not focus_live.focused_on(field, wid):
            return TypeResult(
                stopped="the focus left the prompt's password field while typing"
            )
        _press(ch, app)
        time.sleep(KEY_GAP_SECONDS)
    time.sleep(0.2)
    after = _count(field)
    if after == 0:
        return TypeResult(received=False, returned=False)
    why = field_check(after, len(secret))
    if why:
        return TypeResult(stopped=why)
    if not focus_live.focused_on(field, wid):
        return TypeResult(
            received=True,
            stopped="the focus left the prompt's password field before Return",
        )
    _press_return(app)
    return TypeResult(received=True, returned=True)


def _press_return(app):
    try:
        if app is not None:
            ctrl.key_press("enter", app=app)
        else:
            ctrl.key_press("enter")
    except Exception:
        raise TypingFailed() from None
