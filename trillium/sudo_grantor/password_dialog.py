"""Ask the captain for their password in a hidden-answer dialog.

Apple's own dialog (osascript `display dialog ... with hidden answer`) shows
only bullets while they type. The script goes in on stdin and only the
dialog's wording is an argument; the password comes back on osascript's
stdout pipe, straight into Talon's memory. It is never an argument, a file or
a log line. No Talon import.
"""

import subprocess

_SCRIPT = """on run argv
activate
set reply to display dialog (item 1 of argv) default answer "" with hidden answer with title "Talon sudo grantor" buttons {"Cancel", "Save"} default button "Save" cancel button "Cancel" with icon caution
return text returned of reply
end run
"""


def ask(message, timeout=300):
    """The typed text, or None when the captain cancels or the dialog fails."""
    try:
        proc = subprocess.run(
            ["/usr/bin/osascript", "-", message],
            input=_SCRIPT,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except Exception:
        return None
    if proc.returncode != 0:
        return None
    out = proc.stdout
    proc = None
    return out[:-1] if out.endswith("\n") else out
