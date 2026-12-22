"""Intent: personal details stay out of the repo; `info ...` commands read them
from a git-ignored JSON file (task: take personal details out of public main)."""

import importlib.util
import json
from pathlib import Path

import pytest

_PATH = Path(__file__).parent.parent / "trillium" / "private_info.py"


@pytest.fixture
def pi():
    spec = importlib.util.spec_from_file_location("private_info_under_test", _PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_loads_values_from_file(pi, tmp_path):
    f = tmp_path / "info_private.json"
    f.write_text(json.dumps({"first_name": "Ada"}))
    assert pi.load_private_info(f) == {"first_name": "Ada"}


def test_missing_file_is_empty(pi, tmp_path):
    assert pi.load_private_info(tmp_path / "nope.json") == {}


def test_private_file_is_gitignored():
    import subprocess

    root = _PATH.parent.parent
    r = subprocess.run(
        ["git", "check-ignore", "trillium/info_private.json"],
        cwd=root,
        capture_output=True,
    )
    assert r.returncode == 0
