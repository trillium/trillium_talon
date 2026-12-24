"""Talon glue for herdr_tabs: the `herdr_tab_names` dynamic list + focus action.

The list is rebuilt by a cron job from the talon-poll agent's feed of `herdr tab list` on local + herdr_tabs.HOSTS
(docs/poll-agent.md). With no fresh feed the cron job only starts those calls on herdr_tabs' worker pool and never waits on them; the voice action resolves from the cache. Saved recall window
names/aliases WIN on a clash, so today's recall behaviour is unchanged.
"""

import socket
import subprocess

from talon import Context, Module, actions, cron, ui

from . import herdr_tabs, recall_state, reentry_card
from .click_dictation import arm_click_dictation

mod = Module()
ctx = Context()

mod.list("herdr_tab_names", desc="Spoken forms of herdr tab labels")

REFRESH_INTERVAL = "10s"
# A local `herdr tab list` is back well within this; a slower machine's tabs join at the next tick's rebuild.
APPLY_DELAY = "1s"


def _blocked_names():
    names = {n.lower() for n in recall_state.saved_windows}
    for info in recall_state.saved_windows.values():
        names.update(a.lower() for a in info.get("aliases", []))
    return names


def build_name_map(merged, blocked):
    """{label: label} for unique, non-empty, non-blocked, non-fm-* labels
    across all hosts. merged: [(host, tab)]."""
    return {
        label: label
        for key, label in herdr_tabs.voice_labels(merged).items()
        if key not in blocked and not recall_state.is_forbidden(key)
    }


def _apply(merged):
    """merged: [(host, tab)] across local + remote hosts."""
    name_map = build_name_map(merged, _blocked_names())
    if not name_map:
        ctx.lists["self.herdr_tab_names"] = {}
        return
    ctx.lists["self.herdr_tab_names"] = actions.user.create_spoken_forms_from_map(
        name_map, generate_subsequences=False
    )


def refresh_names():
    """Cron tick (every REFRESH_INTERVAL, never on the voice path): start one
    `herdr tab list` per machine in the background, and rebuild the list from
    the caches APPLY_DELAY later. It never waits on them: a slow or unreachable
    machine takes up to herdr_tabs.TIMEOUT seconds, and waiting would hold
    Talon's cron thread and every cron job behind it."""
    try:
        herdr_tabs.start_refresh()
    except Exception as e:
        print(f"[herdr_tab_voice] refresh failed: {e}")
    cron.after(APPLY_DELAY, apply_cached)


def apply_cached():
    """Rebuild the list from the tab caches; runs no subprocess."""
    try:
        _apply(herdr_tabs.merge_tabs())
    except Exception as e:
        print(f"[herdr_tab_voice] list rebuild failed: {e}")


def _viewing_remote():
    """True when the WezTerm/Herdr window title names a machine other than this
    one (the title is "<server hostname>: <workspace>"). Unreadable -> False."""
    try:
        local = socket.gethostname().split(".")[0].lower()
        for w in ui.windows():
            if w.app.name == herdr_tabs.HOST_APP:
                host = w.title.replace("[mosh]", "").split(":")[0].strip().lower()
                return bool(host) and host != local
    except Exception as e:
        print(f"[herdr_tab_voice] view detect failed: {e}")
    return False


@mod.action_class
class Actions:
    def herdr_tab_focus(label: str):
        """Focus the herdr tab with this label and bring WezTerm forward."""
        # The client's selected machine is UI-only state, so a CLI focus on the
        # wrong machine is invisible. Use the Goto picker whenever the target is
        # remote OR the client is currently viewing a remote machine.
        target = herdr_tabs.resolve_any(label)
        # Re-entry card: async, silent, never delays the switch (inbox-8ckg).
        reentry_card.on_switch(
            herdr_tabs.clean_label(label),
            target[2] if target and not target[0] else None,
        )
        if herdr_tabs.remote_target(label) or _viewing_remote():
            subprocess.run(
                ["open", "-a", herdr_tabs.HOST_APP],
                check=False,
                timeout=herdr_tabs.TIMEOUT,
            )
            actions.sleep("300ms")
            print(f"[herdr_tab_voice] goto picker for {label!r}")
            for kind, value in herdr_tabs.goto_steps(label):
                if kind == "key":
                    actions.key(value)
                else:
                    actions.insert(value)
                actions.sleep("80ms")
            arm_click_dictation()
            return
        herdr_tabs.focus_any(label)
        arm_click_dictation()

    def herdr_tab_next():
        """Focus the next tab in the local (MacBook) Herdr, whatever the focused pane is connected to."""
        herdr_tabs.step_local_tab(1)

    def herdr_tab_previous():
        """Focus the previous tab in the local (MacBook) Herdr, whatever the focused pane is connected to."""
        herdr_tabs.step_local_tab(-1)


cron.interval(REFRESH_INTERVAL, refresh_names)
cron.after("2s", refresh_names)
