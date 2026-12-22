"""Mouth sounds made during "parrot teach new" are only recorded.

Intent (bug fix): they stay in one batch, and none of them repeats a command or opens pondering. A tongue click that
fired used to repeat the last phrase, "parrot teach new" itself, so every such click opened another batch.
"""

import importlib
import json
import re
import sys
import types
from pathlib import Path

import numpy as np
import pytest
import talon

from trillium.plugin.repeater import repeater, sleep_double_click

ROOT = Path(__file__).resolve().parent.parent
PARROT_DIR = ROOT / "trillium/plugin/parrot"
PATTERNS = sorted(json.loads((PARROT_DIR / "patterns.json").read_text()))
SR = 16000
STEP = 0.01
CLICK = ("tongue-click", "alviolar_tongue_click")
KITTY = ("kitty-cmere", "kitty_cmere_tongue_click")


def header_applies(header, mode, tags):
    """Talon's header rule: "and" joins a line to the one above; same-type groups are OR'd, the rest AND'd."""
    groups = []
    for line in header.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        joined, negated, kind, value = re.fullmatch(
            r"(and )?(not )?([\w.]+): (.+)", line
        ).groups()
        active = {"mode": {mode, "all"}, "tag": tags}[kind]
        hit = (value in active) != bool(negated)
        if joined:
            groups[-1][1] = groups[-1][1] and hit
        else:
            groups.append([kind, hit])
    by_kind = {}
    for kind, hit in groups:
        by_kind[kind] = by_kind.get(kind, False) or hit
    return all(by_kind.values())


def sound_handlers():
    """[(header, pattern, action names)] for every live `parrot(...)` line in the repository."""
    out = []
    for path in ROOT.rglob("*.talon"):
        text = path.read_text()
        if not re.search(r"^parrot\(", text, re.MULTILINE):
            continue
        header, body = re.split(r"^-$", text, maxsplit=1, flags=re.MULTILINE)
        for rule in re.finditer(
            r"^parrot\(([\w-]+)\):(.*\n?(?:[ \t]+.*\n?)*)", body, re.MULTILINE
        ):
            out.append((header, rule[1], re.findall(r"user\.(\w+)\(\)", rule[2])))
    return out


HANDLERS = sound_handlers()


class Desk:
    """A Talon with the clip keeper and the repeater loaded: one clock, the real .talon headers, real actions."""

    def __init__(self, clips_talon, base_tags):
        self.clips_talon, self.base_tags = clips_talon, base_tags
        self.mode = "command"
        self.now = 1000.0
        self.timers = {}
        self.repeated, self.pondered = [], []

    def after(self, spec, callback):
        job = object()
        self.timers[job] = (self.now + int(spec.removesuffix("ms")) / 1000, callback)
        return job

    def cancel(self, job):
        self.timers.pop(job, None)

    def say_teach_new(self):
        self.clips_talon.Actions.parrot_teach_new()

    def repeat_phrase(self, _times):
        self.repeated.append(self.now)
        self.say_teach_new()

    def handlers(self, pattern):
        tags = self.base_tags | set(self.clips_talon.ctx.tags)
        return [
            name
            for header, sound, names in HANDLERS
            if sound == pattern and header_applies(header, self.mode, tags)
            for name in names
        ]

    def play(self, seconds, power=0.0):
        service = self.clips_talon.service
        for _ in range(round(seconds / STEP)):
            service.feed(np.full(int(SR * STEP), power / 100, dtype=np.float32))
            self.now += STEP
            service.tick(power)
            for job, (due, callback) in list(self.timers.items()):
                if self.now >= due:
                    del self.timers[job]
                    callback()

    def make(self, sound, before_fire=0.05):
        """One sound: loud for a moment, fires, then quiet until its clip closes."""
        pattern, label = sound
        self.play(before_fire, power=50.0)
        frame = types.SimpleNamespace(power=50.0, classes={label: 0.99})
        self.clips_talon.service.frame(frame, {pattern}, lambda f, a: {})
        for name in self.handlers(pattern):
            getattr(talon.actions.user, name)()
        self.play(1.5)
        # This clock outruns the thread that saves clips, and the audio ring holds only 5 s.
        self.clips_talon.service.queue.join()

    def clips(self):
        meta = Path(self.clips_talon.service.store.root) / "_meta"
        return [json.loads(p.read_text()) for p in sorted(meta.glob("*.json"))]


def awake_only(desk, action):
    """repeater.py overrides the sound actions in command and dictation mode; asleep they do nothing."""
    return lambda: action() if desk.mode != "sleep" else None


@pytest.fixture
def desk(monkeypatch, talon_actions, talon_settings, tmp_path):
    pkg = types.ModuleType("teach_pkg")
    pkg.__path__ = [str(PARROT_DIR)]
    monkeypatch.setitem(sys.modules, "teach_pkg", pkg)
    for name in ("teach_pkg.parrot_clips", "teach_pkg.parrot_clips_talon"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    clips_talon = importlib.import_module("teach_pkg.parrot_clips_talon")
    talon_settings.set("user.parrot_clips_dir", str(tmp_path / "clips"))

    desk = Desk(
        clips_talon, {"user.parrot_on", "user.sleep_cmere_relaunches_pondering"}
    )
    monkeypatch.setattr(
        clips_talon,
        "service",
        type(clips_talon.service)(
            clock=lambda: desk.now, wall=lambda: 1_700_000_000.0 + desk.now
        ),
    )
    monkeypatch.setattr(talon.cron, "after", desk.after)
    monkeypatch.setattr(talon.cron, "cancel", desk.cancel)

    # Nothing else is said, so the last phrase is "parrot teach new" throughout.
    teach = types.SimpleNamespace(trigger="parrot teach new")
    monkeypatch.setattr(repeater, "last_repeatable_cmd", teach)
    monkeypatch.setattr(repeater, "last_repeatable_capture", None)
    monkeypatch.setattr(sleep_double_click, "time_last_click", 0.0)
    # The real loggers append to files in the home folder.
    monkeypatch.setattr(repeater.parrot_logger, "log_parrot_action", lambda *_: None)
    monkeypatch.setattr(repeater, "log_parrot_command", lambda *_, **__: None)
    test_action = talon_actions.register_test_action
    test_action("core", "last_command", lambda: (teach, None))
    test_action("core", "repeat_phrase", desk.repeat_phrase)
    test_action("user", "notify", lambda *_: None)
    test_action("user", "boolean_print", lambda *_: None)
    test_action("user", "pondering_enable", lambda: desk.pondered.append(desk.now))
    for name in ("noise_tongue_click", "noise_cmere", "noise_lip_pop"):
        test_action("user", name, awake_only(desk, getattr(repeater.UserActions, name)))
    talon_actions.user.clear_repeat_overrides()
    yield desk
    clips_talon.service.configure(enabled=False, root=str(tmp_path))


@pytest.mark.parametrize("mode", ["command", "dictation", "sleep"])
def test_sounds_that_fire_while_teaching_stay_in_one_batch_and_do_nothing_else(
    desk, mode
):
    desk.mode = mode
    desk.say_teach_new()
    desk.play(1.0)
    for sound in (CLICK, KITTY, CLICK):
        desk.make(sound)
    assert (desk.repeated, desk.pondered) == ([], [])
    clips = desk.clips()
    assert [c["fired"] for c in clips] == [
        ["tongue-click"],
        ["kitty-cmere"],
        ["tongue-click"],
    ]
    assert {c["kind"] for c in clips} == {"teach"}
    assert len({c["batch"] for c in clips}) == 1


@pytest.mark.parametrize("mode", ["command", "dictation", "sleep"])
def test_no_known_sound_has_an_action_while_teaching(desk, mode):
    desk.mode = mode
    before = {p: desk.handlers(p) for p in PATTERNS}
    assert before["tongue-click"] and before["kitty-cmere"]
    desk.say_teach_new()
    assert {p: desk.handlers(p) for p in PATTERNS} == {p: [] for p in PATTERNS}


def test_a_sound_begun_in_the_last_moment_is_still_only_recorded(desk):
    desk.say_teach_new()
    desk.play(59.9)
    desk.make(CLICK, before_fire=0.3)  # opens inside the minute, fires after it
    assert desk.repeated == []
    assert [c["kind"] for c in desk.clips()] == ["teach"]


def test_the_sounds_work_again_once_the_minute_is_over(desk):
    desk.say_teach_new()
    desk.play(63.0)
    desk.make(KITTY)
    assert len(desk.pondered) == 1


def test_saying_it_again_gives_the_new_batch_its_whole_minute(desk):
    desk.say_teach_new()
    desk.play(40.0)
    desk.say_teach_new()
    desk.play(40.0)  # past the first minute, inside the second
    desk.make(KITTY)
    assert desk.pondered == []


def test_switching_clips_off_ends_the_batch_for_good(desk):
    desk.say_teach_new()
    desk.play(1.0)
    desk.clips_talon.Actions.parrot_clips_off()
    desk.make(KITTY)
    assert len(desk.pondered) == 1
    desk.clips_talon.Actions.parrot_clips_on()
    desk.play(1.0)
    desk.make(KITTY)
    assert len(desk.pondered) == 2
    assert [c["kind"] for c in desk.clips()] == ["auto"]
