"""Heuristic command-kind classifier: matched rule + defining .talon path -> kind.

Files like test_mode_command.talon mix kinds, so rules are checked before paths. Bump
CLASSIFIER_VERSION whenever this changes; the importer then reclassifies all rows.
"""

import re

CLASSIFIER_VERSION = "1"

# rule-text checks first: (compiled regex on rule, kind)
RULE_RULES = [
    (re.compile(r"^lap$"), "Enter key (lap)"),
    (re.compile(r"dictation_ender|dictation_punctuation_ender"), "Dictation enders"),
    # window recall first: "<saved_window_names> <raw_prose>" is window switching, not dictation
    (
        re.compile(r"herdr_tab_names|saved_window_names|running_applications"),
        "Window / tab / app switching",
    ),
    (
        re.compile(r"<user\.(raw_prose|number_prose_unprefixed)>"),
        "Dictation (raw prose)",
    ),
    (
        re.compile(r"ordinals|<number_small> times"),
        "Repeat modifiers (N times, ordinals)",
    ),
    (re.compile(r"\b(destroy|nuke left)\b"), "Delete / clear"),
    (re.compile(r"prose_formatter|word_formatter"), "Text formatting"),
    (re.compile(r"cursorless"), "Cursorless / structural edit"),
]

# path checks: (compiled regex on path, kind)
PATH_RULES = [
    (
        re.compile(
            r"dictation_bravely|dictation_punctuation_ender|prose_overlay_ender"
        ),
        "Dictation enders",
    ),
    (re.compile(r"modes/dictation_mode|prose_overlay"), "Dictation (raw prose)"),
    (
        re.compile(r"to_wake_mode|sleep_mode|command_and_dictation_mode|core/modes/"),
        "Mode switch / sleep / wake",
    ),
    (re.compile(r"/keys/|keys\.talon"), "Keys & typing"),
    (
        re.compile(
            r"window_management|/tabs\.talon|/recall/|herdr_tab|window_bump|window_history|/herder/|focus"
        ),
        "Window / tab / app switching",
    ),
    (
        re.compile(r"mouse|gaze|rango|direct_clicking|centroid|/click"),
        "Mouse / gaze / clicking",
    ),
    (re.compile(r"clear_text|rapid_delete"), "Delete / clear"),
    (re.compile(r"/edit/|/edit\.talon|navigation"), "Editing / navigation"),
    (re.compile(r"core/text/|/text\.talon"), "Text formatting"),
    (re.compile(r"cursorless"), "Cursorless / structural edit"),
    (re.compile(r"repeater"), "Repeat modifiers (N times, ordinals)"),
    (
        re.compile(r"hass|/tv\.talon|bedroom|/media/|media\.talon"),
        "Home automation / media",
    ),
    (re.compile(r"parrot"), "Noise / parrot tooling"),
    (re.compile(r"presentation"), "Presentation (slides)"),
    (
        re.compile(r"/apps/|/tags/|vscode|chrome|browser|address|terminal"),
        "App-specific (browser, terminal, vscode...)",
    ),
    (
        re.compile(
            r"restart_talon|talon_helpers|microphone|/ticket/|slash_commands|screenshot|speak_history|"
            + r"whisper_last|friction|pomodoro|activity|confetti|timestamp|/ray\.talon|core/system"
        ),
        "Talon / system meta, agent tools",
    ),
]


def classify(rule, path):
    if not path:  # v1.x rows carry a rule but no defining file
        return "Legacy v1.x rows (no rule info)"
    for rx, kind in RULE_RULES:
        if rule and rx.search(rule):
            return kind
    for rx, kind in PATH_RULES:
        if path and rx.search(path):
            return kind
    return "Other"
