"""restart_talon quits and opens again only the Talon it runs in.

The bug: on a Mac where a test build of Talon also ran, a live sync's restart quit Talon by name. It reached
the test build and left the real Talon running, so the sync failed waiting for a new launch.
"""

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from trillium.restart_talon_launcher import app_bundle, start_restart

OSACOMPILE = shutil.which("osacompile")


def test_app_bundle_is_the_app_talons_python_runs_from():
    # sys.executable in the Talon beta (0.4.0-1561) on a Mac
    assert (
        app_bundle("/Applications/Talon.app/Contents/Resources/python/bin/python3")
        == "/Applications/Talon.app"
    )
    # A test build unpacked in a work folder
    assert (
        app_bundle(
            "/Users/someone/work/temp/build/Talon.app/Contents/Resources/python/bin/python3"
        )
        == "/Users/someone/work/temp/build/Talon.app"
    )


def test_app_bundle_refuses_a_python_outside_an_app():
    with pytest.raises(ValueError):
        app_bundle("/usr/bin/python3")


# A stay-open applet stands in for Talon: it answers the quit Apple event and stays running until then.
APPLET = """
on run
	do shell script quoted form of "{hook}" & " " & quoted form of (POSIX path of (path to me)) & " $PPID"
end run

on idle
	return 30
end idle
"""

# Each launch logs its app folder, its process id and the HOME it was given. Like Talon it writes
# launch_timestamp at launch, here only inside the scratch home so a launch on the real home writes nothing.
HOOK = """#!/bin/sh
printf '%s\\t%s\\t%s\\n' "$1" "$2" "$HOME" >> '{log}'
if [ "$HOME" = '{home}' ]; then echo "$2" > "$HOME/.talon/launch_timestamp"; fi
"""


def launches(log):
    """(app folder, pid, HOME) per launch, oldest first."""
    if not log.exists():
        return []
    return [
        (Path(app).resolve(), int(pid), home)
        for app, pid, home in (
            line.split("\t") for line in log.read_text().splitlines()
        )
    ]


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.skipif(
    sys.platform != "darwin" or OSACOMPILE is None,
    reason="needs macOS LaunchServices and osacompile",
)
def test_restart_reopens_only_its_own_app_beside_a_copy_with_its_bundle_id(
    tmp_path, monkeypatch
):
    home, other_home = tmp_path / "home", tmp_path / "other-home"
    (home / ".talon").mkdir(parents=True)
    (other_home / ".talon").mkdir(parents=True)
    log, hook, source = (
        tmp_path / "launches.tsv",
        tmp_path / "launched.sh",
        tmp_path / "probe.applescript",
    )
    hook.write_text(HOOK.format(log=log, home=home))
    hook.chmod(0o755)
    source.write_text(APPLET.format(hook=hook))
    ours, other = tmp_path / "ours" / "Probe.app", tmp_path / "other" / "Probe.app"
    ours.parent.mkdir()
    other.parent.mkdir()
    subprocess.run(
        [OSACOMPILE, "-s", "-o", str(ours), str(source)],
        check=True,
        capture_output=True,
    )
    # One bundle id for both copies, as a test build of Talon can share the real one's
    subprocess.run(
        [
            "plutil",
            "-insert",
            "CFBundleIdentifier",
            "-string",
            "com.example.restart-talon-probe",
            str(ours / "Contents" / "Info.plist"),
        ],
        check=True,
    )
    shutil.copytree(ours, other, symlinks=True)
    try:
        subprocess.run(["open", "-n", "--env", f"HOME={home}", str(ours)], check=True)
        subprocess.run(
            ["open", "-n", "--env", f"HOME={other_home}", str(other)], check=True
        )
        deadline = time.monotonic() + 30
        while len(launches(log)) < 2 and time.monotonic() < deadline:
            time.sleep(0.2)
        before = {app: pid for app, pid, _ in launches(log)}
        assert set(before) == {ours.resolve(), other.resolve()}

        monkeypatch.setenv("HOME", str(home))
        restart = start_restart(
            before[ours.resolve()],
            str(ours / "Contents" / "MacOS" / "applet"),
            platform="darwin",
        )
        assert restart.wait(timeout=90) == 0

        new = launches(log)[2:]
        assert [(app, given_home) for app, _, given_home in new] == [
            (ours.resolve(), str(home))
        ]
        new_pid = new[0][1]
        assert not alive(before[ours.resolve()])
        assert alive(new_pid)
        assert alive(before[other.resolve()])
        assert (home / ".talon" / "launch_timestamp").read_text().strip() == str(
            new_pid
        )
        assert (home / ".talon" / "restart_marker").exists()
    finally:
        for _, pid, _ in launches(log):
            if alive(pid):
                os.kill(pid, signal.SIGTERM)
