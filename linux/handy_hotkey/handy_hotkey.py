"""Handy hotkey relay (Linux only).

Talon owns Hyper+Space (see trillium/core/pondering_hotkey_linux.talon), so Handy
cannot register it as its own global shortcut. Talon relays it instead by
running `handy listen toggle`. Delete this folder and revert the .talon rule to undo.
"""

import subprocess

from talon import Module

mod = Module()


@mod.action_class
class Actions:
    def handy_listen_toggle():
        """Toggle Handy's microphone listening via its CLI (non-blocking)"""
        subprocess.Popen(
            ["/usr/bin/handy", "listen", "toggle"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
