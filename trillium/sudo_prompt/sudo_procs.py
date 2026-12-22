"""Find terminal sudo commands that wait for a password.

sudo asks for the password in its terminal and has no child process until the
password is accepted; once accepted it starts the command as its child. So a
sudo process with a terminal and no children for a second is at "Password:",
unless it is stopped (Ctrl-Z) or sits in the background, where it cannot read
its terminal: then it waits for nothing (at_prompt).

A real reading from this Mac, 2026-12-05, while `sudo -k -v` showed "Password:":

  ps -ww -o pid=,ppid=,tty=,ucomm=,args=  ->  93680 93565 ttys099  sudo  sudo -k -v
  proc_listchildpids -> 0 children, proc_pidpath -> /usr/bin/sudo

Pure helpers plus libproc and ps readers; no Talon import.
"""

import ctypes
import os
import subprocess

SUDO_PATHS = {"/usr/bin/sudo", "/opt/homebrew/bin/sudo", "/usr/local/bin/sudo"}

# sudo options that take a value, so the command starts after it.
_VALUE_OPTS = set("CDghprtTUuc")
_LONG_VALUE_OPTS = {
    "--close-from",
    "--chdir",
    "--group",
    "--host",
    "--prompt",
    "--role",
    "--type",
    "--command-timeout",
    "--other-user",
    "--user",
    "--login-class",
}


def describe_sudo_args(args):
    """What a sudo command line asks root for, in plain words."""
    words = args.split()
    if words and os.path.basename(words[0]) == "sudo":
        words = words[1:]
    flags, user = set(), "root"
    i = 0
    while i < len(words):
        w = words[i]
        if w == "--":
            i += 1
            break
        if not w.startswith("-") or w == "-":
            break
        if w.startswith("--"):
            name = w.split("=", 1)[0]
            if name == "--user" and "=" in w:
                user = w.split("=", 1)[1]
            elif name in _LONG_VALUE_OPTS and "=" not in w:
                if name == "--user" and i + 1 < len(words):
                    user = words[i + 1]
                i += 1
            flags.add(name)
            i += 1
            continue
        letters = w[1:]
        for j, ch in enumerate(letters):
            if ch in _VALUE_OPTS:
                value = letters[j + 1 :]
                if not value and i + 1 < len(words):
                    i += 1
                    value = words[i]
                if ch == "u":
                    user = value
                break
            flags.add("-" + ch)
        i += 1
    command = " ".join(words[i:])
    if command:
        return f"{user} to run: {command}"
    if "-v" in flags or "--validate" in flags:
        return "a refresh of your sudo sign-in (sudo -v)"
    if "-l" in flags or "--list" in flags:
        return "a list of your sudo rights (sudo -l)"
    if "-e" in flags or "--edit" in flags:
        return f"{user} to edit files"
    if {"-s", "-i", "--shell", "--login"} & flags:
        return f"a {user} shell"
    return f"{user} rights"


def parse_ps(text):
    """Rows from `ps -axww -o pid=,ppid=,tty=,args=`: dict pid -> row."""
    rows = {}
    for line in text.splitlines():
        parts = line.split(None, 3)
        if len(parts) < 3 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        pid, ppid = int(parts[0]), int(parts[1])
        rows[pid] = {
            "pid": pid,
            "ppid": ppid,
            "tty": parts[2],
            "args": parts[3] if len(parts) > 3 else "",
        }
    return rows


MAX_COMMAND = 300  # characters of sudo's command line kept in a report

_APP_MARKER = ".app/Contents/MacOS/"


def _program_path(args):
    """The executable of a ps args string. Paths may hold spaces, so an app
    bundle's executable is cut at its first word after Contents/MacOS/."""
    if _APP_MARKER in args:
        head, tail = args.split(_APP_MARKER, 1)
        return head + _APP_MARKER + (tail.split()[0] if tail.split() else "")
    return args.split()[0] if args.split() else ""


def _app_name(args):
    if _APP_MARKER in args:
        return os.path.basename(
            args.split(_APP_MARKER, 1)[0]
        )  # ".../Ghostty" from Ghostty.app
    return ""


def describe_waiting_sudo(pid, rows):
    """Report for one sudo at its password prompt, from a ps table.

    Keeps sudo's own command line (what it asks root for) but only the program
    path of each process above it: their arguments may carry private data."""
    row = rows.get(pid)
    if not row:
        return None
    chain = []
    seen = {pid}
    parent = rows.get(row["ppid"])
    while (
        parent and parent["pid"] not in seen and parent["pid"] > 1 and len(chain) < 12
    ):
        chain.append(parent)
        seen.add(parent["pid"])
        parent = rows.get(parent["ppid"])
    asker_row = chain[0] if chain else None
    # The outermost app above the asking program holds the terminal (Ghostty, Terminal, ...).
    apps = [_app_name(r["args"]) for r in chain[1:] if _app_name(r["args"])]
    parent_program = _program_path(asker_row["args"]) if asker_row else ""
    tty = row["tty"] if row["tty"].startswith("tty") else f"tty{row['tty']}"
    return {
        "kind": "terminal_sudo",
        "label": "Terminal sudo",
        "asker": os.path.basename(parent_program),
        "asks_for": describe_sudo_args(row["args"][:MAX_COMMAND]),
        "headline": "Password:",
        "answer_with": "your password, typed in the terminal",
        "buttons": [],
        "text": [],
        "source": "terminal",
        "pid": pid,
        "command": row["args"][:MAX_COMMAND],
        "tty": tty,
        "program": parent_program,
        "program_pid": asker_row["pid"] if asker_row else None,
        "terminal_app": apps[-1] if apps else "",
        "chain": [os.path.basename(_program_path(r["args"])) for r in chain],
    }


# ── live readers (macOS) ──

_libproc = None


def _lib():
    global _libproc
    if _libproc is None:
        _libproc = ctypes.CDLL("/usr/lib/libproc.dylib")
    return _libproc


def sudo_pids():
    """pids of running sudo processes. About 3 ms for 1,100 processes."""
    lib = _lib()
    count = lib.proc_listallpids(None, 0)
    if count <= 0:
        return []
    buf = (ctypes.c_int * (count + 64))()
    count = lib.proc_listallpids(buf, ctypes.sizeof(buf))
    path = ctypes.create_string_buffer(4096)
    found = []
    for pid in buf[: max(count, 0)]:
        # proc_name fails on sudo (it runs as root); proc_pidpath works.
        if (
            pid > 0
            and lib.proc_pidpath(pid, path, 4096) > 0
            and path.value.decode(errors="replace") in SUDO_PATHS
        ):
            found.append(pid)
    return found


JOB_FIELDS = "pid=,ppid=,stat=,pgid=,tpgid=,tty=,args="


def parse_job_states(text):
    """pid -> (stat, pgid, tpgid) from `ps -o pid=,ppid=,stat=,pgid=,tpgid=,tty=,args=`."""
    states = {}
    for line in text.splitlines():
        parts = line.split(None, 6)
        if len(parts) < 5 or not parts[0].isdigit():
            continue
        try:
            states[int(parts[0])] = (parts[2], int(parts[3]), int(parts[4]))
        except ValueError:
            continue
    return states


def at_prompt(stat, pgid, tpgid):
    """True when a process can be reading its terminal now: it is not stopped
    (no T in ps's state) and its process group owns the terminal (+ in the
    state, or the terminal's foreground group is its own)."""
    if "T" in stat:
        return False
    return "+" in stat or (tpgid > 0 and tpgid == pgid)


def read_job_states(pids):
    """ps's reading of these pids' job state (JOB_FIELDS), or "" when ps fails."""
    try:
        return subprocess.run(
            ["/bin/ps", "-o", JOB_FIELDS, "-p", ",".join(str(p) for p in pids)],
            capture_output=True,
            text=True,
            timeout=3,
        ).stdout
    except Exception:
        return ""


def waiting_sudo_pids():
    """sudo processes at their password prompt: childless, not stopped, and in
    their terminal's foreground. None when ps cannot say."""
    childless = [p for p in sudo_pids() if child_count(p) == 0]
    if not childless:
        return set()
    states = parse_job_states(read_job_states(childless))
    return {p for p in childless if p in states and at_prompt(*states[p])}


def child_count(pid):
    buf = (ctypes.c_int * 256)()
    n = _lib().proc_listchildpids(pid, buf, ctypes.sizeof(buf))
    return max(n, 0)


def cwd_of(pid):
    """A process's current folder, or "" when macOS will not say (sudo runs as root)."""
    size = 2352  # struct proc_vnodepathinfo
    buf = ctypes.create_string_buffer(size)
    n = _lib().proc_pidinfo(
        pid, 9, ctypes.c_uint64(0), buf, size
    )  # PROC_PIDVNODEPATHINFO
    if n != size:
        return ""
    return buf.raw[152 : 152 + 1024].split(b"\0", 1)[0].decode(errors="replace")


def read_ps():
    out = subprocess.run(
        ["ps", "-axww", "-o", "pid=,ppid=,tty=,args="],
        capture_output=True,
        text=True,
        timeout=5,
    ).stdout
    return parse_ps(out)
