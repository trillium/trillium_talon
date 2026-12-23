"""Claude desktop permission buttons (apps/claude_desktop).

Intent, from the captain's approved plan (FORK-1366, part claude-prompt-buttons):
saying a Claude permission button's label exactly presses it while Claude is in
front; it reads only alert windows and dialogs, so a bare "send" never presses
Send; it walks a bounded number of nodes.

Fixtures: .tests/fixtures/claude_desktop/trees.json, hand-written in the shape
macOS and Chromium report (see its _note); a tree read from the live Claude app is
still owed.
"""

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIX = json.loads(
    (Path(__file__).parent / "fixtures/claude_desktop/trees.json").read_text()
)

_spec = importlib.util.spec_from_file_location(
    "prompt_buttons_under_test", ROOT / "apps/claude_desktop/prompt_buttons.py"
)
pb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pb)


class El:
    def __init__(self, node):
        self.node = node
        self.children = [El(c) for c in node.get("children", [])]
        self.pressed = []

    def get(self, attr):
        return {
            "AXRole": self.node.get("role"),
            "AXSubrole": self.node.get("subrole"),
            "AXTitle": self.node.get("title"),
        }.get(attr)

    def perform(self, action):
        self.pressed.append(action)


def tree(name):
    return El(FIX[name])


def test_alert_window_buttons_get_their_spoken_forms():
    forms = pb.spoken_buttons(pb.find_buttons(tree("alert_window")))
    assert forms == {
        "always allow": "Always allow",
        "allow once": "Allow once",
        "cancel": "Cancel",
    }


def test_page_dialog_buttons_count_but_the_chat_send_button_does_not():
    forms = pb.spoken_buttons(pb.find_buttons(tree("page_with_dialog")))
    assert forms == {"deny": "Deny", "allow": "Allow…"}


def test_a_page_with_no_dialog_offers_no_button():
    assert pb.find_buttons(tree("page_without_dialog")) == []


def test_a_form_two_buttons_share_is_left_out():
    forms = pb.spoken_buttons(pb.find_buttons(tree("twin_buttons")))
    assert forms == {"deny": "Deny"}


def test_press_performs_axpress_on_the_exact_title_only():
    root = tree("alert_window")
    buttons = pb.find_buttons(root)
    assert pb.press(buttons, "Allow once") is True
    assert [b.pressed for b in buttons] == [[], ["AXPress"], []]
    assert pb.press(buttons, "allow once") is False


def test_walk_stops_after_the_node_budget():
    deep = {
        "role": "AXWindow",
        "subrole": "AXSystemDialog",
        "children": [
            {
                "role": "AXGroup",
                "children": [{"role": "AXButton", "title": f"B{i}"} for i in range(50)],
            }
        ],
    }
    assert len(pb.find_buttons(El(deep), max_nodes=11)) == 9


def test_spoken_form_drops_punctuation():
    assert pb.spoken_form("Allow once…") == "allow once"
    assert pb.spoken_form("…") == ""


def test_the_talon_rule_matches_only_a_whole_spoken_form_in_claude():
    text = (ROOT / "apps/claude_desktop/claude_desktop.talon").read_text()
    assert "app.bundle: com.anthropic.claudefordesktop" in text
    assert "^{user.claude_prompt_button}$:" in text
