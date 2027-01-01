"""The process side of restart_talon: quit one Talon and open its app again.

It imports nothing from talon, so the Talon REPL and the tests can load this file by its path.
"""

import subprocess
import sys
from pathlib import Path

# Another copy of Talon can run on the same Mac, such as a test build under its own HOME, with the
# same process name and even the same bundle id. A quit by name reached such a copy and left this
# Talon running, so the script addresses only this Talon: its process id ($1) and its .app ($2).
RESTART_SCRIPT_MACOS = """
TALON_PID="$1"
TALON_APP="$2"
TIMESTAMP_FILE="$HOME/.talon/launch_timestamp"
RESTART_MARKER="$HOME/.talon/restart_marker"

# Create restart marker so Talon knows this was a restart
touch "$RESTART_MARKER"

OLD_TIMESTAMP=""
if [ -f "$TIMESTAMP_FILE" ]; then
    OLD_TIMESTAMP=$(cat "$TIMESTAMP_FILE")
fi

# The quit Apple event, as `quit app` sends it, to this process alone
osascript -l JavaScript -e 'function run(argv) {
    ObjC.import("AppKit");
    $.NSRunningApplication.runningApplicationWithProcessIdentifier(Number(argv[0])).terminate;
}' "$TALON_PID"

# Wait for this Talon to exit (up to 20 seconds)
for i in $(seq 1 100); do
    if ! kill -0 "$TALON_PID" 2>/dev/null; then
        break
    fi
    sleep 0.2
done

# A second Talon on the same home folder would share its files with the one that did not quit
if kill -0 "$TALON_PID" 2>/dev/null; then
    exit 1
fi

# Brief pause after exit for clean state
sleep 1

# -n always opens a new instance, even if LaunchServices has not yet noticed the old one exit.
# open passes this shell's environment on, HOME included, so a test copy opens in its own home.
open -n "$TALON_APP"

# Wait for timestamp to change (confirms Talon is ready, up to 30 seconds)
for i in $(seq 1 60); do
    if [ -f "$TIMESTAMP_FILE" ]; then
        NEW_TIMESTAMP=$(cat "$TIMESTAMP_FILE")
        if [ "$NEW_TIMESTAMP" != "$OLD_TIMESTAMP" ]; then
            break
        fi
    fi
    sleep 0.5
done
"""

RESTART_SCRIPT_LINUX = """
TIMESTAMP_FILE="$HOME/.talon/launch_timestamp"
RESTART_MARKER="$HOME/.talon/restart_marker"
TALON_RUN="$HOME/talon/run.sh"

touch "$RESTART_MARKER"

OLD_TIMESTAMP=""
if [ -f "$TIMESTAMP_FILE" ]; then
    OLD_TIMESTAMP=$(cat "$TIMESTAMP_FILE")
fi

pkill -f "$HOME/talon/talon"

for i in $(seq 1 50); do
    if ! pgrep -f "$HOME/talon/talon" > /dev/null 2>&1; then
        break
    fi
    sleep 0.2
done

sleep 1

nohup "$TALON_RUN" > /dev/null 2>&1 &

for i in $(seq 1 60); do
    if [ -f "$TIMESTAMP_FILE" ]; then
        NEW_TIMESTAMP=$(cat "$TIMESTAMP_FILE")
        if [ "$NEW_TIMESTAMP" != "$OLD_TIMESTAMP" ]; then
            break
        fi
    fi
    sleep 0.5
done
"""


def app_bundle(executable: str) -> str:
    """The .app folder holding `executable`; Talon's Python runs from Talon.app/Contents/Resources/python/bin."""
    for folder in Path(executable).parents:
        if folder.suffix == ".app":
            return str(folder)
    raise ValueError(f"{executable} is not inside an .app folder")


def start_restart(
    pid: int, executable: str, platform: str = sys.platform
) -> subprocess.Popen:
    """Start the script that quits a Talon and opens it again, in its own session so it outlives that Talon.

    On macOS it quits the Talon with process id `pid` and opens the .app holding `executable`. On Linux it
    still quits and starts the Talon in ~/talon.
    """
    if platform == "linux":
        argv = ["/bin/bash", "-c", RESTART_SCRIPT_LINUX]
    else:
        # bash -c takes the word after the script as $0
        argv = [
            "/bin/bash",
            "-c",
            RESTART_SCRIPT_MACOS,
            "restart_talon",
            str(pid),
            app_bundle(executable),
        ]
    return subprocess.Popen(
        argv,
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
