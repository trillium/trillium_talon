"""Live check: the running Talon detector reads a real terminal sudo prompt.

Opens `sudo -k -v` in a hidden pseudo-terminal, so a real "Password:" prompt
waits there and nothing appears on screen except the detector's own notice.
Then it waits for the live detector (trillium/sudo_prompt) to report that sudo
in ~/.talon/sudo_prompts.jsonl, closes the terminal (which ends sudo) and waits
for the "closed" report. It never types into the prompt.

`sudo -v` is used because it asks for a password even where sudoers has a
NOPASSWD rule for commands (verifypw defaults to "all").

Run with the system Python while Talon runs:  python3 .tests/lab/sudo_prompt_live_check.py [hold-seconds]
hold-seconds keeps the prompt open that long after the detector reports it (default 0).
Exit 0 when both reports arrive, 1 otherwise.
"""

import json
import os
import pty
import select
import sys
import time

REPORT_PATH = os.path.expanduser("~/.talon/sudo_prompts.jsonl")
HOLD = float(sys.argv[1]) if len(sys.argv) > 1 else 0.0


def read_new(offset):
    try:
        with open(REPORT_PATH) as f:
            f.seek(offset)
            return [json.loads(line) for line in f if line.strip()]
    except FileNotFoundError:
        return []


def wait_for(offset, pid, event, seconds):
    deadline = time.time() + seconds
    while time.time() < deadline:
        for rep in read_new(offset):
            if rep.get("pid") == pid and rep.get("event") == event:
                return rep
        time.sleep(0.2)
    return None


def main():
    offset = os.path.getsize(REPORT_PATH) if os.path.exists(REPORT_PATH) else 0
    pid, fd = pty.fork()
    if pid == 0:
        os.execv("/usr/bin/sudo", ["sudo", "-k", "-v"])
    shown = b""
    deadline = time.time() + 10
    while time.time() < deadline and b"assword" not in shown:
        ready, _, _ = select.select([fd], [], [], 0.5)
        if ready:
            shown += os.read(fd, 1024)
    print(f"sudo pid {pid} shows: {shown.decode(errors='replace').strip()!r}")
    opened = wait_for(offset, pid, "open", 10)
    time.sleep(HOLD)
    os.close(fd)  # ends sudo; nothing was typed
    for _ in range(50):
        if os.waitpid(pid, os.WNOHANG)[0]:
            break
        time.sleep(0.1)
    closed = wait_for(offset, pid, "closed", 10)
    print("open report:", json.dumps(opened, ensure_ascii=False))
    print("closed report:", json.dumps(closed, ensure_ascii=False))
    ok = bool(opened and closed and opened.get("kind") == "terminal_sudo")
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
