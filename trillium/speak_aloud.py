"""
speak_aloud - Speak text in the background with macOS `say` ("speak clip")
"""

import subprocess

from talon import Module, app, cron

mod = Module()

# Samantha at 190 words a minute, the voice of the shell's SAY wrapper. Starting `say`
# itself needs no wrapper installed, and cancel's terminate reaches the speech: a
# wrapper's `say` child would keep speaking. A Mac without Samantha uses its default voice.
SAY = ["say", "-v", "Samantha", "-r", "190"]

_say_processes = []


def say_background_process(text):
    """Start `say` for the text in the background (non-blocking) and track the process"""
    if app.platform != "mac":
        print(f"[speak_aloud] nothing spoken: this needs macOS say, not {app.platform}")
        return

    try:
        proc = subprocess.Popen([*SAY, text], start_new_session=True)
    except Exception as error:
        print(f"[speak_aloud] could not start say: {error}")
        return
    _say_processes.append(proc)

    # Instead of starting a thread every time, use a timer to periodically clean up
    if not getattr(say_background_process, "_cleanup_scheduled", False):
        say_background_process._cleanup_scheduled = True

        def periodic_cleanup():
            _cleanup_say_processes()
            # Only continue cleanup if there are still processes running
            if len(_say_processes) > 0:
                cron.after("2s", periodic_cleanup)
            else:
                say_background_process._cleanup_scheduled = False

        cron.after("2s", periodic_cleanup)


def _cleanup_say_processes():
    """Check and clean up finished `say` processes"""
    global _say_processes
    for proc in _say_processes[:]:
        if proc.poll() is not None:
            proc.wait()
            _say_processes.remove(proc)


def cancel_say_processes():
    """Terminate all running `say` processes"""
    global _say_processes
    for proc in _say_processes[:]:
        if proc.poll() is None:
            proc.terminate()
            proc.wait()
        _say_processes.remove(proc)


@mod.action_class
class Actions:
    def speak_aloud(text: str):
        """Speak the given text aloud in the background"""
        say_background_process(text)

    def speak_aloud_cancel():
        """Stop all speech started by speak_aloud"""
        cancel_say_processes()


# Example usage in Talon REPL:
# from trillium.speak_aloud import Actions
# Actions.speak_aloud("Hello world")
# Actions.speak_aloud_cancel()
