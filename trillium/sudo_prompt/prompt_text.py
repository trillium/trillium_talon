"""Name a macOS security prompt from the words in its window.

The headline templates are Apple's own English wording, copied on macOS 26.3
from SecurityAgent.bundle (Localizable.loctable, the admin and keychain
windows) and coreautha.bundle (UIAgent.loctable, the Touch ID window). Apple
fills each %@ with the asking app's name and the item, key or keychain.

Pure: no Talon import. The detector reads text and button titles only; it never
reads a text field's value and never presses anything.
"""

import re

KIND_LABELS = {
    "terminal_sudo": "Terminal sudo",
    "admin_change": "Admin change",
    "keychain_item": "Keychain item",
    "keychain_key": "Keychain key",
    "keychain_unlock": "Keychain unlock",
    "touch_id": "Touch ID",
    "unknown": "Security prompt",
}

# Apple's prompt programs, by bundle id.
PROMPT_BUNDLES = {
    "com.apple.SecurityAgent": "SecurityAgent",
    "com.apple.LocalAuthentication.UIAgent": "coreautha",
}

# (kind, Apple's template, which %@ names the asking app, what it asks for).
# In the last field {1} and {2} are the template's first and second %@.
HEADLINES = [
    ("admin_change", "%1$@ wants to make changes.", 1, "admin rights to make changes"),
    (
        "admin_change",
        "You must type an administrator’s name and password to make changes to %1$@.",
        1,
        "admin rights to make changes",
    ),
    (
        "admin_change",
        "You must type the name and password of a user in the “%1$@” group to make changes to %2$@.",
        2,
        "a user in the “{1}” group to make changes",
    ),
    (
        "keychain_item",
        "%1$@ wants to use your confidential information stored in “%2$@” in your keychain.",
        1,
        "use the keychain item “{2}”",
    ),
    (
        "keychain_item",
        "%1$@ wants to use your .Mac password. %2$@",
        1,
        "use your .Mac password",
    ),
    (
        "keychain_item",
        "%1$@ wants to decrypt the “%2$@” item in your keychain.",
        1,
        "decrypt the keychain item “{2}”",
    ),
    (
        "keychain_item",
        "%1$@ wants to add the “%2$@” item to your keychain.",
        1,
        "add the keychain item “{2}”",
    ),
    (
        "keychain_item",
        "%1$@ wants to delete the “%2$@” item from your keychain.",
        1,
        "delete the keychain item “{2}”",
    ),
    (
        "keychain_item",
        "%1$@ wants to change the owner of the “%2$@” item in your keychain (the owner of the item is the one allowed to change access permissions).",
        1,
        "change the owner of the keychain item “{2}”",
    ),
    (
        "keychain_item",
        "%1$@ wants to change access permissions of the “%2$@” item in your keychain.",
        1,
        "change who may use the keychain item “{2}”",
    ),
    (
        "keychain_item",
        "%1$@ has been updated. Do you want to allow the new version to access the same keychain items (such as passwords) as the previous version?",
        1,
        "let its new version use the same keychain items",
    ),
    (
        "keychain_item",
        "%1$@ may have been updated or changed, perhaps during a software update. Because of this you need to allow permission to use the keychain item.",
        1,
        "use a keychain item after an update",
    ),
    (
        "keychain_item",
        "%1$@ has been updated. Do you want to change all your keychain items to allow the new version access to your keychain?",
        1,
        "let its new version use all your keychain items",
    ),
    (
        "keychain_item",
        "%1$@ has been updated and moved. Do you want to change all your keychain items to allow the new version access to your keychain?",
        1,
        "let its new version use all your keychain items",
    ),
    (
        "keychain_item",
        "An application named %1$@ needs to access your keychain, but there is an existing version. Do you want to change all your keychain items to allow the new version access to your keychain?",
        1,
        "let its new version use all your keychain items",
    ),
    (
        "keychain_key",
        "%1$@ wants to sign using key “%2$@” in your keychain.",
        1,
        "sign using the key “{2}”",
    ),
    (
        "keychain_key",
        "%1$@ wants to sign with key “%2$@” in your keychain.",
        1,
        "sign with the key “{2}”",
    ),
    (
        "keychain_key",
        "%1$@ wants to encrypt using key “%2$@” in your keychain.",
        1,
        "encrypt using the key “{2}”",
    ),
    (
        "keychain_key",
        "%1$@ wants to export key “%2$@” from your keychain.",
        1,
        "export the key “{2}”",
    ),
    (
        "keychain_key",
        "%1$@ wants to import key “%2$@” into your keychain.",
        1,
        "import the key “{2}”",
    ),
    (
        "keychain_key",
        "%1$@ wants to access key “%2$@” in your keychain.",
        1,
        "use the key “{2}”",
    ),
    (
        "keychain_key",
        "%1$@ wants to derive a key from key “%2$@” in your keychain.",
        1,
        "derive a key from the key “{2}”",
    ),
    (
        "keychain_unlock",
        "%1$@ wants to use the “%2$@” keychain.",
        1,
        "unlock the “{2}” keychain",
    ),
    (
        "keychain_unlock",
        "%1$@ may have been updated or changed, perhaps during a software update. Because of this you need to allow permission to use the keychain.",
        1,
        "use the keychain after an update",
    ),
    ("touch_id", "%@ is trying to %@.", 1, "{2}"),
    (
        "touch_id",
        "%@ needs to authenticate to continue.",
        1,
        "authenticate to continue",
    ),
]

# Lines that say how the prompt is answered, besides the "... to allow this." family.
ANSWER_LINES = {
    "Do you want to allow this?",
    "Do you want to allow access to this item?",
    "Please enter the keychain password.",
    "Touch ID to Make Changes.",
}

_PLACEHOLDER = re.compile(r"%(?:\d+\$)?@")


def normalize(text):
    """One spacing and quote style for Apple's text and for what the screen shows."""
    text = (text or "").replace(" ", " ").replace("’", "'")
    text = text.replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", text).strip()


def _compile(template):
    """Apple's template as a whole-line pattern; each %@ becomes a group."""
    parts = _PLACEHOLDER.split(normalize(template))
    return re.compile("^" + "(.+?)".join(re.escape(p) for p in parts) + "$")


_COMPILED = [(kind, _compile(t), asker, asks) for kind, t, asker, asks in HEADLINES]


def _lines(texts):
    out = []
    for t in texts or ():
        for line in str(t).splitlines():
            line = normalize(line)
            if line:
                out.append(line)
    return out


def match_headline(line):
    """(kind, asker, asks_for) when the line is one of Apple's prompt headlines."""
    line = normalize(line)
    for kind, pattern, asker, asks in _COMPILED:
        m = pattern.match(line)
        if m:
            groups = ("",) + m.groups() + ("", "")  # {1} is the first %@
            return kind, groups[asker], asks.format(*groups)
    return None


def is_answer_line(line):
    line = normalize(line)
    return (
        line.endswith("to allow this.")
        or line.startswith("To allow this,")
        or line in {normalize(a) for a in ANSWER_LINES}
    )


def read_prompt(texts, buttons=(), bundle=""):
    """Name the prompt a window shows.

    texts: the window's static text, in screen order. buttons: button titles.
    bundle: the bundle id of the program that drew the window.
    Returns a report dict, or None when there is nothing to read.
    """
    lines = _lines(texts)
    buttons = [normalize(b) for b in buttons or () if normalize(b)]
    if not lines and not buttons:
        return None
    kind, asker, asks_for, headline = "unknown", "", "", ""
    for line in lines:
        hit = match_headline(line)
        if hit:
            kind, asker, asks_for = hit
            headline = line
            break
    answer = next((line for line in lines if is_answer_line(line)), "")
    if kind == "unknown" and bundle not in PROMPT_BUNDLES:
        return None
    if kind == "unknown":
        headline = lines[0] if lines else ""
    return {
        "kind": kind,
        "label": KIND_LABELS[kind],
        "asker": asker,
        "asks_for": asks_for,
        "headline": headline,
        "answer_with": answer,
        "buttons": buttons,
        "text": lines,
        "source": PROMPT_BUNDLES.get(bundle, bundle),
    }


# Accessibility roles whose words the reader keeps. A text field's value is
# never read: it may hold what the person typed.
_TEXT_ROLES = {"AXStaticText"}
_BUTTON_ROLES = {"AXButton"}


def walk_window(element, max_nodes=400, max_depth=12):
    """(texts, buttons) from an accessibility element tree, read only.

    Uses only element.get(attribute) and element.children, so it works on Talon's
    talon.mac.ui.Element. Never performs an action on any element."""
    texts, buttons = [], []
    stack = [(element, 0)]
    seen = 0
    while stack and seen < max_nodes:
        el, depth = stack.pop()
        seen += 1
        try:
            role = el.get("AXRole")
        except Exception:
            continue
        try:
            if role in _TEXT_ROLES:
                value = el.get("AXValue")
                if isinstance(value, str) and value.strip():
                    texts.append(value)
            elif role in _BUTTON_ROLES:
                title = el.get("AXTitle") or el.get("AXDescription")
                if isinstance(title, str) and title.strip():
                    buttons.append(title)
        except Exception:
            pass
        if depth >= max_depth:
            continue
        try:
            kids = list(el.children)
        except Exception:
            kids = []
        for kid in reversed(kids):
            stack.append((kid, depth + 1))
    return texts, buttons
