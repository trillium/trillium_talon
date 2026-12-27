"""Plugins find their tools and files under the home folder of the computer they run on.

Source: these plugins named one Mac's home folder. On a Mac whose user has another name,
"brain" filed no idea and failed on the missing speak, the speak review had no entries,
and OpenSuperWhisper did not follow the microphone, though that Mac had each tool.

Each test gives the plugin another home folder. Programs a plugin would start are only
noted down: the real ones speak aloud, file ideas and open windows.
"""

import json
import shutil
import subprocess

import pytest

# From the speak repo's own config/rewrites.json and rewrites-review.json.
REWRITES = {
    "pronunciation": {"daemon": "day-mon", "stdin": "standard in"},
    "phrase_rewrites": {},
}
REVIEWED = {
    "pronunciation:daemon": {
        "word": "daemon",
        "value": "day-mon",
        "section": "pronunciation",
        "status": "unnecessary",
        "reviewed_at": 1771705503.253969,
    }
}

COMPOSER_STATE = ".local/state/herdr/plugins/trillium.hello-panel"


@pytest.fixture
def home(tmp_path, monkeypatch):
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("HOME", str(folder))
    return folder


@pytest.fixture
def started(monkeypatch):
    """The command line and environment of each program a plugin starts."""
    programs = []

    def note(argv, **kwargs):
        programs.append((argv, kwargs.get("env")))
        return subprocess.CompletedProcess(argv, 0, stdout="idea-7k2\n")

    monkeypatch.setattr(subprocess, "Popen", note)
    monkeypatch.setattr(subprocess, "run", note)
    return programs


@pytest.fixture
def speak_config(home):
    folder = home / "code/speak/config"
    folder.mkdir(parents=True)
    (folder / "rewrites.json").write_text(json.dumps(REWRITES))
    (folder / "rewrites-review.json").write_text(json.dumps(REVIEWED))


def test_brain_files_the_idea_and_confirms_aloud(
    home, started, load_plugin, talon_actions
):
    talon_actions.register_test_action("user", "mode_indicator_set_color", str)
    brain = load_plugin("trillium.plugin.brain.brain")

    brain.Actions.brain_capture("a lamp that follows the sun")

    (idea, idea_env), (speak, _) = started
    assert idea[:3] == ["idea", "q", "a lamp that follows the sun"]
    assert f"{home}/.local/bin" in idea_env["PATH"].split(":")
    assert speak == [f"{home}/code/speak/bin/speak", "--enqueue", "Captured."]


def test_speak_review_presents_what_was_not_reviewed(
    home, speak_config, started, load_plugin
):
    review = load_plugin("trillium.plugin.speak_review.speak_review")

    review.Actions.speak_review_start()

    ((argv, env),) = started
    assert argv == [
        f"{home}/code/speak/bin/speak",
        "--enqueue",
        "stdin ... standard in",
    ]
    assert f"{home}/.local/bin" in env["PATH"].split(":")


def test_speak_scratchpad_knows_the_rewrites_that_exist(
    home, speak_config, started, load_plugin
):
    scratchpad = load_plugin("trillium.plugin.speak_review.speak_flag")

    assert scratchpad._load_existing_rewrites() == {
        "daemon": "day-mon",
        "stdin": "standard in",
    }

    scratchpad.Actions.speak_scratchpad_cancel()

    ((argv, env),) = started
    assert argv[0] == f"{home}/code/speak/bin/speak"
    assert f"{home}/.local/bin" in env["PATH"].split(":")


def test_speak_aloud_runs_this_homes_say(home, started, load_plugin):
    speech = load_plugin("trillium.speak_aloud")

    speech.Actions.speak_aloud("The build passed")

    assert [argv for argv, _ in started] == [
        [f"{home}/bashrc_dir/public/SAY", "The build passed"]
    ]


def test_open_super_whisper_follows_the_microphone(
    home, started, load_plugin, talon_actions, monkeypatch
):
    osw = home / ".local/bin/osw"
    osw.parent.mkdir(parents=True)
    osw.touch()
    talon_actions.register_test_action("", "next", lambda name: None)
    change_mic = load_plugin("trillium.microphone.change_mic")
    monkeypatch.setattr(change_mic, "HANDY", home / "not-installed")

    change_mic.SoundActions.set_microphone("Wireless GO II RX")

    assert [argv for argv, _ in started] == [[str(osw), "mic", "Wireless GO II RX"]]


def test_snag_runs_the_token_picker(home, python_tool, load_plugin, talon_actions):
    bun = home / ".bun/bin/bun"
    bun.parent.mkdir(parents=True)
    python_tool(bun, "import json, sys; print(json.dumps(sys.argv[1:]))")
    ran = []
    talon_actions.register_test_action(
        "user",
        "system_command_nb",
        lambda command: ran.append(subprocess.check_output(command, shell=True)),
    )
    grab = load_plugin("trillium.plugin.grab.grab")

    grab.Actions.snag_copy("parlay")

    assert [json.loads(arguments) for arguments in ran] == [
        [f"{home}/code/herdr-hats-spike/grab.ts", "parlay", "--copy"]
    ]


def test_context_hud_lists_the_generators_commands(home, python_tool, load_plugin):
    bun = home / ".bun/bin/bun"
    bun.parent.mkdir(parents=True)
    generator = f"{home}/code/voice-cockpit/voice-commands.ts"
    commands = [{"plugin": "contexthud", "command": "hide keys"}]
    python_tool(
        bun,
        f"""
import sys
if sys.argv[1:] == [{generator!r}, "--json"]:
    print({json.dumps(commands)!r})
""",
    )
    hud = load_plugin("trillium.plugin.contexthud.contexthud")

    assert hud._load_commands() == commands


def test_composer_bridge_shares_the_composers_state_folder(home, load_plugin):
    state = home / COMPOSER_STATE
    state.mkdir(parents=True)
    (state / "focused_pane_id").write_text("w1:p5")
    composer = load_plugin("trillium.plugin.herder.composer_cursorless")

    pane_id, _ = composer._read_focused_pane_sentinel()
    composer._log("fired copy=False")

    assert pane_id == "w1:p5"
    assert "fired copy=False" in (state / "composer.log").read_text()


def test_ticket_agent_gets_this_homes_tools(home, started, load_plugin):
    agent = load_plugin("trillium.ticket.agent")

    agent.spawn_refinement_agent("fix the lamp", "talon", "talon")

    ((argv, env),) = started
    prompt = argv[argv.index("-p") + 1]
    assert f"\n{home}/bashrc_dir/commandline-ai-ask/bin/ask-user.sh -m " in prompt
    assert f"{home}/bin" in env["PATH"].split(":")


def test_logs_overlay_reads_this_homes_talon_log(home, load_plugin):
    (home / ".talon").mkdir()
    (home / ".talon/talon.log").write_text(
        "2026-12-22 20:23:32.934 ERROR debug: user.notes (user/notes.py) import failed\n"
    )
    logs = load_plugin("core.system.logs.logs_overlay")

    logs.gather()

    assert [(entry.level, entry.message) for entry in logs.get_visible_entries()] == [
        ("ERROR", "debug: user.notes (user/notes.py) import failed")
    ]


@pytest.fixture
def workspaces(home, tmp_path, load_plugin, monkeypatch, talon_actions):
    """The workspace plugin on a copy of the repo's registry, which it writes to."""
    talon_actions.register_test_action("user", "notify", lambda *a, **k: None)
    plugin = load_plugin("trillium.workspace.workspace")
    registry = tmp_path / "workspaces.json"
    shutil.copy(plugin.REGISTRY_FILE, registry)
    monkeypatch.setattr(plugin, "REGISTRY_FILE", registry)
    plugin._load_registry()
    return plugin


def test_a_shared_workspace_opens_from_this_home(home, workspaces, started):
    workspaces.Actions.workspace_open("movies")

    assert [argv for argv, _ in started] == [["code", f"{home}/Movies"]]


def test_a_workspace_added_on_one_computer_opens_on_another(
    home, tmp_path, workspaces, started, monkeypatch
):
    monkeypatch.setattr(
        workspaces, "_get_current_workspace_path", lambda: f"{home}/code/lamp"
    )
    workspaces.Actions.workspace_add_current()
    monkeypatch.setenv("HOME", str(tmp_path / "other"))
    workspaces._load_registry()
    started.clear()

    workspaces.Actions.workspace_open("lamp")

    assert [argv for argv, _ in started] == [["code", f"{tmp_path}/other/code/lamp"]]


def test_the_open_workspace_is_found_in_the_registry(
    home, workspaces, monkeypatch, talon_actions
):
    monkeypatch.setattr(
        workspaces, "_get_current_workspace_path", lambda: f"{home}/Movies"
    )
    removed = []
    talon_actions.register_test_action(
        "user", "workspace_remove_by_alias", removed.append
    )

    workspaces.Actions.workspace_remove_current()

    assert removed == ["movies"]
