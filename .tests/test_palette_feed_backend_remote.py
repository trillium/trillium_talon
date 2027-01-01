"""`TalonBackend.remote` and `.repeater` over a stub Talon registry.

The ask: every remote button runs the real Talon command, and Repeat last and Reverse
run through the existing repeater. The registry holds what Chrome's Talon has: Chrome's
own file (it sets `browser` and `user.tabs`), the tabs file those tags bring in, and an
edit command active in every app. Both live CommandImpl shapes are covered, as in
`test_palette_feed_impl_shapes.py`.
"""

import types

import pytest
from talon import scope

from trillium.palette_feed import palette_feed
from trillium.palette_feed.api import Config, PaletteApi
from trillium.palette_feed.limits import RateLimiter
from trillium.palette_feed.remote import RepeaterDenied, RepeaterFailed

TOKEN = "t" * 43
AUTH = {"Authorization": f"Bearer {TOKEN}"}

CHROME = "user.trillium_talon.apps.chrome.chrome.talon"
TABS = "user.trillium_talon.core.windows_and_tabs.tabs.talon"
EDIT = "user.trillium_talon.core.edit.edit_command.talon"

RESTART_RULE = "^sudo (restart talon | talon restart)$"


class _Leaf:
    def __init__(self, key, value):
        self.key = key
        self.value = value


class _Match:
    """Talon's Match: `walk()` yields the leaves outside any NOT."""

    def __init__(self, *leaves):
        self._leaves = [_Leaf(k, v) for k, v in leaves]

    def walk(self):
        return iter(self._leaves)


class _Ctx:
    def __init__(self, path, match, tags=()):
        self.path = path
        self._match = match
        self.tags = frozenset(tags)


CONTEXTS = [
    _Ctx(CHROME, _Match(("app", "chrome")), {"browser", "user.tabs"}),
    _Ctx(TABS, _Match(("tag", "user.tabs"))),
    _Ctx(EDIT, None),
]
BY_PATH = {c.path: c for c in CONTEXTS}

# (rule, context, line, action script) as the files have them.
SPEC = [
    ("profile switch", CHROME, 7, 'user.chrome_mod("shift-m")'),
    ("tab (open | new)", TABS, 4, "app.tab_open()"),
    ("tab next", TABS, 6, "app.tab_next()"),
    ("go tab <number>", TABS, 9, "user.tab_jump(number)"),
    ("copy that", EDIT, 37, "edit.copy()"),
]


class _Rule:
    def __init__(self, text):
        self.rule = text


class _Script:
    def __init__(self, start_line, code):
        self.start_line = start_line
        self.code = code


class Impl040:
    def __init__(self, rule, context, line, code):
        self.ctx = BY_PATH[context]
        self.rule = _Rule(rule)
        self.script = _Script(line, code)


class ImplRefactored(Impl040):
    def __init__(self, rule, context, line, code):
        super().__init__(rule, context, line, code)
        self.trigger = rule
        self.lineno = line


@pytest.fixture
def chrome_scope():
    scope.reset()
    scope.update(
        {
            "app": {"name": "Google Chrome", "bundle": "com.google.Chrome"},
            "mode": ["command"],
        }
    )
    yield scope
    scope.reset()


@pytest.fixture
def serve(monkeypatch, chrome_scope):
    def build(shape):
        monkeypatch.setattr(
            palette_feed,
            "registry",
            types.SimpleNamespace(
                commands={f"g{i}": [shape(*row)] for i, row in enumerate(SPEC)},
                lists={},
                tags=frozenset(),
                active_contexts=lambda: tuple(CONTEXTS),
            ),
        )
        return PaletteApi(
            TOKEN, palette_feed.TalonBackend(), RateLimiter(100, 1.0), Config()
        )

    return build


@pytest.fixture
def repeater_actions(talon_actions):
    """The repeater's three actions, recording what the backend asked of them. `ran` is
    what repeat and reverse answer: whether it ran."""
    calls = []
    stand_in = types.SimpleNamespace(calls=calls, ran=True)
    status = {
        "repeat": {"label": "tab next", "rules": ["tab next"]},
        "reverse": {"label": "tab (last | previous)", "rules": ["tab next"]},
    }
    talon_actions.register_test_action("user", "repeater_status", lambda: status)
    talon_actions.register_test_action(
        "user", "repeater_repeat_last", lambda: calls.append("repeat") or stand_in.ran
    )
    talon_actions.register_test_action(
        "user", "repeater_reverse_last", lambda: calls.append("reverse") or stand_in.ran
    )
    stand_in.status = status
    return stand_in


@pytest.fixture
def main_thread(monkeypatch):
    """Talon's cron runs the scheduled job; here it runs at once on the calling thread."""
    monkeypatch.setattr(
        palette_feed, "cron", types.SimpleNamespace(after=lambda _delay, job: job())
    )


@pytest.mark.parametrize("shape", [Impl040, ImplRefactored])
def test_the_remote_shows_the_apps_commands_with_the_ids_execute_takes(
    serve, repeater_actions, shape
):
    api = serve(shape)
    remote = api.handle("GET", "/remote", AUTH).body
    ids = {
        c["rule"]: c["id"]
        for c in api.handle("GET", "/commands", AUTH).body["commands"]
    }

    assert remote["app"]["name"] == "Google Chrome"
    assert [
        (g["title"], [b["label"] for b in g["buttons"]]) for g in remote["groups"]
    ] == [
        ("chrome", ["profile switch"]),
        ("tabs", ["tab open", "tab next"]),
    ]
    for group in remote["groups"]:
        for button in group["buttons"]:
            assert button["id"] == ids[button["rule"]]
    assert remote["repeater"] == {
        "repeat": "tab next",
        "reverse": "tab (last | previous)",
    }


def test_the_remote_still_serves_buttons_on_a_host_without_the_repeater(
    serve, talon_actions
):
    def missing():
        raise AttributeError("Couldn't find action user.repeater_status")

    talon_actions.register_test_action("user", "repeater_status", missing)
    remote = serve(ImplRefactored).handle("GET", "/remote", AUTH).body
    assert remote["repeater"] is None
    assert remote["count"] == 3


@pytest.mark.parametrize("do", ["repeat", "reverse"])
def test_the_repeater_runs_on_the_main_thread_and_says_what_it_acted_on(
    serve, repeater_actions, main_thread, do
):
    assert (
        palette_feed.TalonBackend().repeater(do) == repeater_actions.status[do]["label"]
    )
    assert repeater_actions.calls == [do]


def test_the_repeater_never_reruns_a_denied_command(
    serve, repeater_actions, main_thread
):
    """Saying "sudo restart talon" and tapping Repeat must not restart Talon again."""
    repeater_actions.status["repeat"] = {"label": RESTART_RULE, "rules": [RESTART_RULE]}
    with pytest.raises(RepeaterDenied):
        palette_feed.TalonBackend().repeater("repeat")
    assert repeater_actions.calls == []


@pytest.mark.parametrize("do", ["repeat", "reverse"])
def test_a_repeater_that_did_not_run_is_a_failure_naming_what_it_acted_on(
    serve, repeater_actions, main_thread, do
):
    """Reverse after "volume up" did nothing on the MacBook and was answered as done."""
    repeater_actions.ran = False
    with pytest.raises(RepeaterFailed) as failed:
        palette_feed.TalonBackend().repeater(do)
    assert str(failed.value) == repeater_actions.status[do]["label"]


def test_nothing_to_act_on_is_not_a_failure(serve, repeater_actions, main_thread):
    repeater_actions.ran = False
    repeater_actions.status["reverse"] = {"label": "", "rules": []}
    assert palette_feed.TalonBackend().repeater("reverse") == ""


def test_asleep_the_remote_has_no_buttons(serve, repeater_actions, chrome_scope):
    """On the MacBook asleep, Chrome's `mode: all` slide commands stayed active, and their
    phrase matched a sleep-mode rule instead; a button there could only fail."""
    chrome_scope.update({"mode": ["all", "sleep"]})
    remote = serve(ImplRefactored).handle("GET", "/remote", AUTH).body
    assert remote["groups"] == [] and remote["count"] == 0
