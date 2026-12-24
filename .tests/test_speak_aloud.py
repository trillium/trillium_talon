"""The "speak clip" command speaks with a voice every Mac has, and says why when it cannot.

Source: "speak clip" started a SAY wrapper script from a folder no computer has, so every
Mac fell back to plain `say` in its default voice, and the Linux laptop, which has no
`say`, spoke nothing and logged nothing.
"""

import json
import os

from talon import app


def test_speak_clip_speaks_with_samantha_at_190_on_a_mac(
    tmp_path, python_tool, load_plugin, monkeypatch
):
    spoken = tmp_path / "spoken.json"
    folder = tmp_path / "bin"
    folder.mkdir()
    python_tool(
        folder / "say",
        f"import json, sys; open({str(spoken)!r}, 'w').write(json.dumps(sys.argv[1:]))",
    )
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(app, "platform", "mac")
    speech = load_plugin("trillium.speak_aloud")

    speech.Actions.speak_aloud("The build passed")
    for proc in speech._say_processes:
        proc.wait()

    assert json.loads(spoken.read_text()) == [
        "-v",
        "Samantha",
        "-r",
        "190",
        "The build passed",
    ]


def test_speak_clip_on_linux_says_why_nothing_is_spoken(
    tmp_path, load_plugin, monkeypatch, capsys
):
    monkeypatch.setenv("PATH", str(tmp_path / "no-say-here"))
    monkeypatch.setattr(app, "platform", "linux")
    speech = load_plugin("trillium.speak_aloud")

    speech.Actions.speak_aloud("The build passed")

    out = capsys.readouterr().out
    assert speech._say_processes == []
    assert "nothing spoken" in out
    assert "linux" in out
