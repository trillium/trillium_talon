"""Find the buttons of a Claude desktop permission prompt in an accessibility tree.

Pure: no Talon import. Elements need only .get(attribute), .children and, for
press(), .perform(action), so Talon's talon.mac.ui.Element and a test double both work.

Two kinds of prompt are read:
  - a macOS alert window Claude raises (AXSystemDialog or AXDialog window): every
    button in it counts;
  - a dialog drawn in Claude's page (Chromium reports ARIA dialogs with a subrole
    containing "Dialog", or an AXSheet): only buttons inside such a dialog count, so a
    bare "send" never reaches the chat's Send button.
"""

import re

BUTTON_ROLE = "AXButton"
MAX_NODES = 400
MAX_DEPTH = 16
DIALOG_ROLES = {"AXSheet"}


def is_dialog(el):
    try:
        return el.get("AXRole") in DIALOG_ROLES or "Dialog" in (
            el.get("AXSubrole") or ""
        )
    except Exception:
        return False


def title_of(el):
    try:
        title = el.get("AXTitle") or el.get("AXDescription")
    except Exception:
        return ""
    return title.strip() if isinstance(title, str) else ""


def spoken_form(label):
    """The words a person says for a label: lower case, punctuation dropped.

    "Always allow" -> "always allow"; "Allow once…" -> "allow once". "" when nothing
    speakable is left."""
    return re.sub(r"[^a-z0-9]+", " ", label.lower()).strip()


def find_buttons(window, max_nodes=MAX_NODES, max_depth=MAX_DEPTH):
    """The button elements of the prompts in one window, at most max_nodes visited.

    A window that is itself a dialog yields all its buttons; any other window yields
    only buttons that sit under a dialog element."""
    found = []
    stack = [(window, 0, is_dialog(window))]
    seen = 0
    while stack and seen < max_nodes:
        el, depth, in_dialog = stack.pop()
        seen += 1
        try:
            role = el.get("AXRole")
        except Exception:
            continue
        if role == BUTTON_ROLE and in_dialog:
            found.append(el)
            continue
        if depth >= max_depth:
            continue
        try:
            kids = list(el.children)
        except Exception:
            kids = []
        for kid in reversed(kids):
            stack.append((kid, depth + 1, in_dialog or is_dialog(kid)))
    return found


def spoken_buttons(buttons):
    """{spoken form: exact title}. A form two buttons share is left out: pressing it would guess."""
    forms, ambiguous = {}, set()
    for b in buttons:
        title = title_of(b)
        form = spoken_form(title)
        if not form:
            continue
        if form in forms:
            ambiguous.add(form)
        forms[form] = title
    return {f: t for f, t in forms.items() if f not in ambiguous}


def press(buttons, title):
    """AXPress the one button whose title is exactly this. False when none or several match."""
    hits = [b for b in buttons if title_of(b) == title]
    if len(hits) != 1:
        return False
    hits[0].perform("AXPress")
    return True
