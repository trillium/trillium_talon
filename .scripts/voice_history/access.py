"""Only your own account can open what this history is made of."""

import os
import stat
import subprocess
import sys
from pathlib import Path


def private_paths(src, index):
    """Closing a folder closes everything in it, files written later included.

    The older audio index sits in a code checkout other accounts share, so only its files close.
    """
    app_support = Path(src.home, "Library", "Application Support")
    old_index = Path(src.legacy_talon_recordings_db)
    return [
        path
        for path in (
            Path(index).parent,
            Path(src.home, ".talon"),
            app_support / "com.pais.handy",
            app_support / "ru.starmel.OpenSuperWhisper",
            app_support / "superwhisper",
            *(
                old_index.with_name(old_index.name + end)
                for end in ("", "-wal", "-shm")
            ),
        )
        if path.exists()
    ]


def is_open(path):
    """Whether another account can reach it, by its mode or by a macOS access list."""
    if os.stat(path).st_mode & 0o077:
        return True
    if sys.platform != "darwin":
        return False
    listing = subprocess.run(
        ["/bin/ls", "-lde", str(path)], capture_output=True, text=True, check=True
    )
    return " allow " in listing.stdout


def close(paths):
    """Close each open path to every other account; returns the ones it had to close."""
    closed = [path for path in paths if is_open(path)]
    for path in closed:
        if sys.platform == "darwin":
            subprocess.run(["/bin/chmod", "-N", str(path)], check=True)
        folder = stat.S_ISDIR(os.stat(path).st_mode)
        os.chmod(path, 0o700 if folder else 0o600)
    return closed
