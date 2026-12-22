"""The python_tool fixture (conftest.py), which several runner tests use as a stand-in
for a real command-line tool.

Intent: the suite passes on a Mac as it does in CI, so the stand-ins run when the test
interpreter's path holds a space, as it does for a checkout or virtual environment under
macOS's "Application Support". CI's interpreter path has no space, so this test puts
the interpreter under such a folder itself.
"""

import json
import subprocess
import sys

REPORT_ITSELF = """\
import json, os, sys
print(json.dumps({"pid": os.getpid(), "argv": sys.argv[1:], "stdin": sys.stdin.read()}))
"""


def test_a_stand_in_runs_under_an_interpreter_whose_path_holds_a_space(
    tmp_path, monkeypatch, python_tool
):
    spaced = tmp_path / "Application Support" / "python"
    spaced.parent.mkdir()
    spaced.symlink_to(sys.executable)
    monkeypatch.setattr(sys, "executable", str(spaced))
    tool = python_tool(tmp_path / "fake-tool", REPORT_ITSELF)
    proc = subprocess.Popen(
        [tool, "--tab", "wK:t2 b"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    out, _ = proc.communicate("typed on stdin", timeout=10)
    assert proc.returncode == 0
    # The same pid: the body is the launched process, so killing it leaves no orphan.
    assert json.loads(out) == {
        "pid": proc.pid,
        "argv": ["--tab", "wK:t2 b"],
        "stdin": "typed on stdin",
    }
