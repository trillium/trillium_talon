"""Which Python asks OBS: the broadcast commands and the mode bar both run their OBS
scripts with it, because Talon's own Python has no obsws_python.

It registers nothing with Talon, so importing it does not tie the mode bar to
obs_scene_state.py's list, ready callback and reloads.
"""

import functools
import shutil
import subprocess
from pathlib import Path

from talon import settings

# Homebrew's and python.org's; Talon's PATH usually holds neither folder.
_INSTALLED_PYTHONS = ("/opt/homebrew/bin/python3", "/usr/local/bin/python3")


def _imports_obs_client(python: str) -> bool:
    try:
        result = subprocess.run(
            [python, "-c", "import obsws_python"], capture_output=True, timeout=5
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


# A failed search raises, which the cache does not keep, so installing obsws-python
# takes effect without a Talon restart.
@functools.cache
def _find_obs_python() -> str:
    """The first Python on this Mac that can import obsws_python. A Mac often has
    several, and the python3 on Talon's PATH is usually Apple's, which cannot."""
    pyenv = sorted(Path.home().glob(".pyenv/versions/*/bin/python3"), reverse=True)
    for python in (shutil.which("python3"), *map(str, pyenv), *_INSTALLED_PYTHONS):
        if python and _imports_obs_client(python):
            return python
    raise FileNotFoundError(
        "no Python can import obsws_python; install obsws-python or set user.mode_indicator_obs_python"
    )


def obs_python() -> str:
    """The Python the setting names, else the one found; FileNotFoundError if none."""
    return settings.get("user.mode_indicator_obs_python", "") or _find_obs_python()
