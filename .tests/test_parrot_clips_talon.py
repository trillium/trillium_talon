"""parrot_clips_talon must not read settings at import and must survive them raising."""

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

_DIR = Path(__file__).resolve().parent.parent / "trillium/plugin/parrot"


@pytest.fixture
def pct(monkeypatch):
    import talon

    pkg = types.ModuleType("pc_pkg")
    pkg.__path__ = [str(_DIR)]
    monkeypatch.setitem(sys.modules, "pc_pkg", pkg)
    for name in ("pc_pkg.parrot_clips", "pc_pkg.parrot_clips_talon"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    mod = importlib.import_module("pc_pkg.parrot_clips_talon")
    mod._configured[0] = False
    mod._hooked[0] = False
    mod._retries[0] = 0
    mod.service.configure(enabled=False, root="/nonexistent")
    registered = []
    monkeypatch.setattr(
        talon.app, "register", staticmethod(lambda e, cb: registered.append((e, cb)))
    )
    mod.registered = registered
    yield mod
    mod.service.configure(enabled=False, root="/nonexistent")


class Settings:
    def __init__(self):
        self.ready = False
        self.reads = 0
        self.watchers = []

    def get(self, name):
        self.reads += 1
        if not self.ready:
            raise KeyError(name)
        return {
            "user.parrot_clips_dir": "/tmp/pc-test",
            "user.parrot_clips_power_floor": 33.0,
        }.get(name)

    def register(self, name, cb):
        if not self.ready:
            raise KeyError(name)
        self.watchers.append((name, cb))


def test_start_reads_no_settings_at_import_time(pct, monkeypatch):
    st = Settings()
    monkeypatch.setattr(pct, "settings", st)
    pct.start(16000)
    assert st.reads == 0
    assert [e for e, _ in pct.registered] == ["ready"]
    assert not pct.service.enabled


def test_settings_raising_then_succeeding(pct, monkeypatch):
    st = Settings()
    monkeypatch.setattr(pct, "settings", st)
    pct.start(16000)
    pct.apply_settings()  # KeyError on every read: falls back to defaults, no raise
    assert pct.service.enabled and pct.service.power_floor == 20.0
    assert pct._configured[0] is False  # remembers it has not seen real settings
    st.ready = True
    pct.registered[0][1]()  # app 'ready'
    assert pct._configured[0] is True and pct._hooked[0] is True
    assert pct.service.power_floor == 33.0
    assert [n for n, _ in st.watchers] == list(
        pct.DEFAULTS
    )  # every setting, so a URL set later applies


def test_action_configures_lazily(pct, monkeypatch):
    st = Settings()
    st.ready = True
    monkeypatch.setattr(pct, "settings", st)
    pct._sample_rate[0] = 16000
    pct.ensure_configured()
    assert pct.service.enabled and pct.service.power_floor == 33.0
    reads = st.reads
    pct.ensure_configured()  # already configured: no further reads
    assert st.reads == reads


def test_register_failure_never_raises(pct, monkeypatch):
    import talon

    monkeypatch.setattr(talon.app, "register", staticmethod(lambda e, cb: 1 / 0))
    pct.start(16000)  # logged, not raised


@pytest.fixture
def practicing(pct, talon_actions, talon_settings, monkeypatch, tmp_path):
    """The actions on a configured service, with their notices and Talon's timers on a hand-run clock."""
    import talon

    said, jobs, now = [], {}, [0.0]
    talon_actions.register_test_action("user", "notify", lambda t, *_: said.append(t))

    def after(spec, callback):
        job = object()
        jobs[job] = (now[0] + int(spec.removesuffix("ms")) / 1000, callback)
        return job

    def pass_time(seconds):
        now[0] += seconds
        due = sorted(
            (at, id(job), job) for job, (at, _) in jobs.items() if at <= now[0]
        )
        for _, _, job in due:
            if job in jobs:
                jobs.pop(job)[1]()

    monkeypatch.setattr(talon.cron, "after", after)
    monkeypatch.setattr(talon.cron, "cancel", lambda job: jobs.pop(job, None))
    monkeypatch.setattr(pct.ctx, "tags", [], raising=False)
    # "parrot clips on" and "off" configure the service again from settings. With no folder
    # set there it moves to ~/.talon/parrot_clips, and a discard still queued lands in the
    # real outbox, which a Mac running Talon with a trainer set sends to that trainer.
    talon_settings.set("user.parrot_clips_dir", str(tmp_path / "pc"))
    pct.apply_settings()
    pct.said, pct.pass_time = said, pass_time
    return pct


def test_practice_shows_the_batch_count_when_it_ends(practicing):
    """Intent: "parrot practice <sound>" shows the count at the end, also after "stop"."""
    practicing.Actions.parrot_practice("kitty_cmere_tongue_click")
    batch = practicing.service.last_practice[0]
    assert practicing.said == ["practice: make the kitty sound for 60 s"]
    practicing.service.practice_counts[batch] = (
        7  # the worker's tally, tested with the clips
    )
    practicing.pass_time(62.5)
    assert practicing.said[-1] == "practice: kept 7 kitty clips"

    practicing.said.clear()
    practicing.Actions.parrot_practice_stop()  # the service's own minute is still running
    practicing.pass_time(0.5)
    assert practicing.said == ["practice: kept 7 kitty clips"]
    practicing.Actions.parrot_practice_stop()
    assert practicing.said[-1] == "no practice running"


def test_stop_gives_the_sounds_back(practicing):
    """Intent: the sounds are inert only while a batch is open."""
    practicing.Actions.parrot_practice("alviolar_tongue_click")
    assert practicing.ctx.tags == ["user.parrot_practicing"]
    practicing.Actions.parrot_practice_stop()
    assert practicing.ctx.tags == []


def _teach(pct):
    pct.Actions.parrot_teach_new()


def _practice(pct):
    pct.Actions.parrot_practice("lip_pop")


@pytest.mark.parametrize(
    "first, second",
    [(_teach, _practice), (_practice, _teach)],
    ids=["teach new then practice", "practice then teach new"],
)
def test_the_later_batch_keeps_the_sounds_for_its_whole_minute(
    practicing, first, second
):
    """Intent: no sound acts during a batch, also one that replaced another."""
    first(practicing)
    practicing.pass_time(40)
    second(practicing)
    practicing.pass_time(40)  # past the first minute, inside the second
    assert practicing.ctx.tags == ["user.parrot_practicing"]
    practicing.pass_time(23)
    assert practicing.ctx.tags == []


def test_discarding_old_practice_leaves_the_teach_batch_quiet(practicing):
    """Intent: no sound acts while "parrot teach new" records."""
    _practice(practicing)
    _teach(practicing)
    practicing.Actions.parrot_practice_discard()
    assert practicing.said[-1] == "discarded the pop practice"
    assert practicing.ctx.tags == ["user.parrot_practicing"]


@pytest.mark.parametrize(
    "end",
    [
        lambda pct: pct.pass_time(62),  # the time limit
        lambda pct: pct.Actions.parrot_practice_discard(),
        lambda pct: pct.Actions.parrot_clips_off(),
    ],
    ids=["time limit", "discard", "clips off"],
)
def test_every_end_of_a_batch_gives_the_sounds_back(practicing, end):
    """Intent: the sounds are inert only while a batch is open."""
    practicing.Actions.parrot_practice("kitty_cmere_tongue_click")
    assert practicing.ctx.tags == ["user.parrot_practicing"]
    end(practicing)
    assert practicing.ctx.tags == []
    practicing.Actions.parrot_clips_on()


def test_clips_off_and_on_keep_the_test_clip_folder(practicing, tmp_path):
    """Intent: running these tests writes nothing under the home folder. "parrot clips on"
    configures the service again from settings, so its records must stay in the test's folder."""
    practicing.Actions.parrot_clips_off()
    practicing.Actions.parrot_clips_on()
    practicing.Actions.parrot_practice("kitty_cmere_tongue_click")
    practicing.Actions.parrot_practice_discard()
    practicing.service.queue.join()
    records = [
        json.loads(p.read_text()) for p in (tmp_path / "pc" / "_outbox").glob("*.json")
    ]
    assert [(r["kind"], r["intended"]) for r in records] == [
        ("discard", "kitty_cmere_tongue_click")
    ]


def test_discard_says_why_it_did_not_go_through(practicing, monkeypatch):
    """Intent: discard is the check before practice clips train, so it must not mislead."""
    practicing.Actions.parrot_practice_discard()
    assert practicing.said[-1] == "no practice batch to discard"
    practicing.Actions.parrot_practice("lip_pop")
    monkeypatch.setattr(practicing.service, "_submit", lambda job: False)  # queue full
    practicing.Actions.parrot_practice_discard()
    assert practicing.said[-1] == "discard did not go through, say it again"
    practicing.Actions.parrot_clips_off()
    practicing.Actions.parrot_practice_discard()
    assert practicing.said[-1] == "parrot clips are off"
    practicing.Actions.parrot_clips_on()
