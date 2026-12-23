"""OpenSuperWhisper and Handy follow Talon's microphone; a Mac without them still switches its own.

Source: the repository owner's own edit on their MacBook, kept with a guard for Macs without Handy.
"""

import pytest

from trillium.microphone import change_mic


@pytest.fixture
def apps(monkeypatch, tmp_path):
    """Where the osw and Handy programs would be; a test creates them to have the apps installed."""
    osw, handy = tmp_path / "osw", tmp_path / "handy"
    monkeypatch.setattr(change_mic, "OSW", osw)
    monkeypatch.setattr(change_mic, "HANDY", handy)
    return osw, handy


@pytest.fixture
def started(monkeypatch):
    """The command lines a switch starts. Nothing runs: the real ones would switch this Mac's apps."""
    commands = []
    monkeypatch.setattr(
        change_mic.subprocess, "Popen", lambda argv, **kwargs: commands.append(argv)
    )
    return commands


@pytest.fixture
def talon_mic(talon_actions):
    """The names passed on to Talon's own set_microphone."""
    names = []
    talon_actions.register_test_action("", "next", names.append)
    return names


@pytest.mark.parametrize(
    ("mic", "handy_name"),
    [
        ("MacBook Pro Microphone", "MacBook Pro Microphone"),
        # Handy's command line calls the system's own choice "default"
        ("System Default", "default"),
    ],
)
def test_both_apps_follow_the_microphone(apps, started, talon_mic, mic, handy_name):
    osw, handy = apps
    osw.touch()
    handy.touch()

    change_mic.SoundActions.set_microphone(mic)

    assert started == [[str(osw), "mic", mic], [str(handy), "mic", handy_name]]


def test_without_the_apps_talon_still_switches(apps, started, talon_mic):
    change_mic.SoundActions.set_microphone("MacBook Pro Microphone")

    assert talon_mic == ["MacBook Pro Microphone"]
    assert started == []
