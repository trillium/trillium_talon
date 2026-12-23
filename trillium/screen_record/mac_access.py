"""macOS privacy checks for the recorder: Screen Recording and Microphone.

ffmpeg runs as Talon's child, so these answers are Talon's own grants.
Pure Python (ctypes), no talon import, no pyobjc (Talon bundles none).
"""

from __future__ import annotations

import ctypes
import subprocess
import sys

SCREEN_SETTING = (
    "System Settings > Privacy & Security > Screen & System Audio Recording > Talon"
)
MIC_SETTING = "System Settings > Privacy & Security > Microphone > Talon"
SCREEN_PANE = (
    "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"
)
MIC_PANE = "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone"

_CG = "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
_AVF = "/System/Library/Frameworks/AVFoundation.framework/AVFoundation"
_OBJC = "/usr/lib/libobjc.A.dylib"

# AVAuthorizationStatus
NOT_DETERMINED, RESTRICTED, DENIED, AUTHORIZED = 0, 1, 2, 3


def screen_allowed():
    """CGPreflightScreenCaptureAccess: True once Talon may record the screen."""
    if sys.platform != "darwin":
        return True
    cg = ctypes.CDLL(_CG)
    cg.CGPreflightScreenCaptureAccess.restype = ctypes.c_bool
    return bool(cg.CGPreflightScreenCaptureAccess())


def request_screen():
    """Adds Talon to the Screen Recording list; macOS shows its prompt the first time."""
    cg = ctypes.CDLL(_CG)
    cg.CGRequestScreenCaptureAccess.restype = ctypes.c_bool
    return bool(cg.CGRequestScreenCaptureAccess())


def mic_status():
    """[AVCaptureDevice authorizationStatusForMediaType:AVMediaTypeAudio]."""
    if sys.platform != "darwin":
        return AUTHORIZED
    avf = ctypes.CDLL(_AVF)
    objc = ctypes.CDLL(
        _OBJC
    )  # a private handle, so these prototypes touch no one else's
    objc.objc_getClass.restype = ctypes.c_void_p
    objc.objc_getClass.argtypes = [ctypes.c_char_p]
    objc.sel_registerName.restype = ctypes.c_void_p
    objc.sel_registerName.argtypes = [ctypes.c_char_p]
    send = objc.objc_msgSend
    send.restype = ctypes.c_long
    send.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    audio = ctypes.c_void_p.in_dll(avf, "AVMediaTypeAudio").value
    device = objc.objc_getClass(b"AVCaptureDevice")
    return int(
        send(device, objc.sel_registerName(b"authorizationStatusForMediaType:"), audio)
    )


def mic_allowed():
    """Denied or restricted blocks the recording; not yet asked lets macOS ask."""
    return mic_status() not in (RESTRICTED, DENIED)


def open_pane(url):
    subprocess.Popen(
        ["/usr/bin/open", url],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
