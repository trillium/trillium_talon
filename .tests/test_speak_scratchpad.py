"""The speak scratchpad lists what was spoken and applies only what is typed below it.

Source: a bug. The scratchpad listed the words "entries" and "total", the two field names
of the speak command's answer, instead of the last ten spoken texts.

fixtures/speak/history.json is what the speak command printed for `--history 10` over
twelve sample texts. One of them has --- in its middle, the scratchpad's own separator.
"""

import subprocess
import tempfile
import threading
from pathlib import Path

import pytest

HISTORY = Path(__file__).parent / "fixtures/speak/history.json"


@pytest.fixture
def use_scratchpad(tmp_path, monkeypatch, load_plugin):
    """Open the scratchpad, type `typed` below the separator and close its tab.

    Returns the file as the editor opened it and the speak commands that followed. The
    real programs would speak aloud, change the word list and open a window.
    """
    scratchpad = load_plugin("trillium.plugin.speak_review.speak_flag")
    monkeypatch.setattr(scratchpad, "REWRITES_FILE", tmp_path / "no-rewrites-yet.json")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    def use(typed=""):
        opened, spoken_to = [], []

        def run(argv, **kwargs):
            if argv == [scratchpad.SPEAK, "--history", "10"]:
                return subprocess.CompletedProcess(argv, 0, HISTORY.read_text())
            if argv[0] == "code":
                file = Path(argv[-1])
                opened.append(file.read_text())
                file.write_text(opened[0] + typed)
            else:
                spoken_to.append(argv[1:])
            return subprocess.CompletedProcess(argv, 0)

        monkeypatch.setattr(subprocess, "run", run)
        monkeypatch.setattr(subprocess, "Popen", run)

        others = set(threading.enumerate())
        scratchpad.Actions.speak_scratchpad()
        for editor in set(threading.enumerate()) - others:
            editor.join()
        return opened[0], spoken_to

    return use


def test_the_last_ten_spoken_texts_are_listed_above_the_separator(use_scratchpad):
    opened, _ = use_scratchpad()

    lines = opened.splitlines()
    assert lines[: lines.index("---")] == [
        '"All done. The branch is up to date."',
        '"Note: stdin is read twice."',
        '"I kept your notes --- nothing was deleted. Next: the changelog."',
        '"Three findings from the review: 1. The cache never expires. 2. The retry has no limit."',
        '"Merged: the scene list now follows OBS."',
        '"Build finished in ninety seconds."',
        '"I pushed the parrot change."',
        '"The daemon is back up."',
        '"Talon restarted in four seconds."',
        '"The live sync finished with no errors."',
    ]


def test_only_the_lines_typed_below_the_separator_are_applied(use_scratchpad):
    _, spoken_to = use_scratchpad(typed="kubectl\nnginx: engine x\n")

    assert spoken_to == [
        ["--flag", "kubectl"],
        ["--rewrites", "fix", "nginx=engine x"],
        ["--enqueue", "Scratchpad done: 1 flagged, 1 rewrites added."],
    ]
