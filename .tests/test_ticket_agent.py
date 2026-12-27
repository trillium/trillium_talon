"""The ticket agent asks its questions through the ask script its computer has.

Source: the agent was told to ask through ask-user.sh in a folder no computer has, with a
`-v summary` flag the script rejects ("illegal option -- v"), so it could never ask, and
where no ask script exists it was still told to run one.

The agent itself is only noted down, never started: the real one runs Claude.
"""

import os
import subprocess

import pytest


@pytest.fixture
def home(tmp_path, monkeypatch):
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("HOME", str(folder))
    return folder


@pytest.fixture
def prompt_for(home, load_plugin, monkeypatch):
    """The prompt the agent is started with, for one dictated idea."""
    started = []
    monkeypatch.setattr(
        subprocess, "Popen", lambda argv, **kwargs: started.append(argv)
    )
    agent = load_plugin("trillium.ticket.agent")

    def prompt():
        agent.spawn_refinement_agent("fix the lamp", "talon", "talon")
        (argv,) = started
        return argv[argv.index("-p") + 1]

    return prompt


def executable(path):
    path.parent.mkdir(parents=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    return path


def test_agent_asks_through_the_shell_config_checkouts_script(home, prompt_for):
    script = executable(home / "bashrc_public/commandline-ai-ask/bin/ask-user.sh")

    assert f'\n{script} -m "Your question here"\n' in prompt_for()


def test_agent_asks_through_an_ask_script_on_its_path(
    tmp_path, prompt_for, monkeypatch
):
    script = executable(tmp_path / "bin/ask-user.sh")
    monkeypatch.setenv("PATH", f"{script.parent}{os.pathsep}{os.environ['PATH']}")

    assert f'\n{script} -m "Your question here"\n' in prompt_for()


def test_agent_without_an_ask_script_files_from_the_dictation(prompt_for):
    prompt = prompt_for()

    assert "ask-user.sh" not in prompt
    assert "Ask the user a question" not in prompt
    assert "file the ticket from the dictation alone" in prompt
