# Mapping for reversing navigation modifiers
REVERSE_MODIFIERS = {
    "left": "right",
    "right": "left",
    "lineUp": "lineDown",
    "lineDown": "lineUp",
    "wordLeft": "wordRight",
    "wordRight": "wordLeft",
    "word": "wordLeft",  # "word" alone means wordRight, so opposite is wordLeft
}

# Mapping for reversing special keys
REVERSE_SPECIAL_KEYS = {
    "pageup": "pagedown",
    "pagedown": "pageup",
    "home": "end",
    "end": "home",
}

# Line-ender commands (bravely / gravely / slap / lap — see
# core/modes/dictation_ender.talon-list, plus the command-mode `lap`). They
# submit a line and have NO natural opposite, so the reverse-sound double-click
# chain would go dead after one. Their "reverse" instead RE-ARMS the automated
# SuperWhisper reverse-sound / pondering listening queue (re-enter pondering), so
# the reverse double-click still has something to fire. Extend this set as new
# enders are added (keep it in sync with dictation_ender.talon-list).
LINE_ENDER_TRIGGERS = {"lap", "slap", "bravely", "gravely"}
# The reverse action for a line-ender: (namespace, action_name, args) — re-enter
# the pondering / SuperWhisper reverse-listen state.
LINE_ENDER_REVERSE_ACTION = ("user", "pondering_enable", ())

# Combined mapping with trigger, opposite, and action
OPPOSITES = {
    # "upper"/"downer" are spoken in TWO contexts with the same words: Rango
    # (tag: browser, rango.talon) and herdr's rapid scroll (tag: user.herder_panel,
    # herder_nav.talon) — this dict is flat/context-blind (see repeater.py), so
    # there can only be one entry; upper_downer_opposite() (herder_scroll.py)
    # branches on the focused app at call time to pick the right one.
    "upper": {
        "trigger": "downer",
        "action": ("user", "upper_downer_opposite", ("down",))
    },
    "downer": {
        "trigger": "upper",
        "action": ("user", "upper_downer_opposite", ("up",))
    },
    "north": {
        "trigger": "south",
        "action": ("edit", "down", ())
    },
    "south": {
        "trigger": "north",
        "action": ("edit", "up", ())
    },
    # east/west
    "east": {
        "trigger": "west",
        "action": ("edit", "left", ())
    },
    "west": {
        "trigger": "east",
        "action": ("edit", "right", ())
    },
    # scroll up/down (page up/down)
    "scroll up": {
        "trigger": "scroll down",
        "action": ("edit", "page_down", ())
    },
    "scroll down": {
        "trigger": "scroll up",
        "action": ("edit", "page_up", ())
    },
    # go page up/down
    "go page up": {
        "trigger": "go page down",
        "action": ("edit", "page_down", ())
    },
    "go page down": {
        "trigger": "go page up",
        "action": ("edit", "page_up", ())
    },
    # special key (page up/down, home/end, etc.)
    "<user.special_key>": {
        "trigger": "reverse",
        "action": ("user", "special_key_opposite", ())
    },
    # go top/bottom
    "go top": {
        "trigger": "go bottom",
        "action": ("edit", "file_end", ())
    },
    "go bottom": {
        "trigger": "go top",
        "action": ("edit", "file_start", ())
    },
    # go way directions
    "go way left": {
        "trigger": "go way right",
        "action": ("edit", "line_end", ())
    },
    "go way right": {
        "trigger": "go way left",
        "action": ("edit", "line_start", ())  # Actually runs line_start twice in the original
    },
    "go way up": {
        "trigger": "go way down",
        "action": ("edit", "file_end", ())
    },
    "go way down": {
        "trigger": "go way up",
        "action": ("edit", "file_start", ())
    },
    # go line start/end
    "go line start": {
        "trigger": "go line end",
        "action": ("edit", "line_end", ())
    },
    "go line end": {
        "trigger": "go line start",
        "action": ("edit", "line_start", ())
    },
    # head/tail
    "head": {
        "trigger": "tail",
        "action": ("edit", "line_end", ())
    },
    "tail": {
        "trigger": "head",
        "action": ("edit", "line_start", ())
    },
    # indent more/less
    "indent [more]": {
        "trigger": "(indent less | out dent)",
        "action": ("edit", "indent_less", ())
    },
    "(indent less | out dent)": {
        "trigger": "indent [more]",
        "action": ("edit", "indent_more", ())
    },
    # tab navigation
    "tab next": {
        "trigger": "tab (last | previous)",
        "action": ("app", "tab_previous", ())
    },
    "tab (last | previous)": {
        "trigger": "tab next",
        "action": ("app", "tab_next", ())
    },
    # presentation slides: keys are the command RULE text as the repeater logs it
    # ('^' and '$' stripped), so each spoken form of the rule needs its own entry.
    "[<phrase>] slide next": {
        "trigger": "slide previous",
        "action": ("user", "slide_previous", ())
    },
    "slide next [<phrase>]": {
        "trigger": "slide previous",
        "action": ("user", "slide_previous", ())
    },
    "[<phrase>] slide previous": {
        "trigger": "slide next",
        "action": ("user", "slide_next", ())
    },
    "slide previous [<phrase>]": {
        "trigger": "slide next",
        "action": ("user", "slide_next", ())
    },
    # herdr workspace navigation ("space next" / "space back|previous")
    "space next": {
        "trigger": "space (back | previous)",
        "action": ("user", "herder_ws_cycle", (-1,))
    },
    "space (back | previous)": {
        "trigger": "space next",
        "action": ("user", "herder_ws_cycle", (1,))
    },
    # window navigation
    "window next": {
        "trigger": "window (last | previous)",
        "action": ("app", "window_previous", ())
    },
    "window (last | previous)": {
        "trigger": "window next",
        "action": ("app", "window_next", ())
    },
    # terminal navigation
    "terminal next": {
        "trigger": "terminal (last | previous)",
        "action": ("user", "vscode", ("workbench.action.terminal.focusPrevious",))
    },
    "terminal (last | previous)": {
        "trigger": "terminal next",
        "action": ("user", "vscode", ("workbench.action.terminal.focusNext",))
    },
    # convo navigation (messages app)
    "[go] (convo | tab) next": {
        "trigger": "[go] (convo | tab) previous",
        "action": ("actions", "key", ("ctrl-shift-tab",))
    },
    "[go] (convo | tab) previous": {
        "trigger": "[go] (convo | tab) next",
        "action": ("actions", "key", ("ctrl-tab",))
    },
    # wheel scrolling
    "wheel up": {
        "trigger": "wheel down",
        "action": ("user", "mouse_scroll_down", ())
    },
    "wheel down": {
        "trigger": "wheel up",
        "action": ("user", "mouse_scroll_up", ())
    },
    # mouse clock navigation
    "<user.letters_colors>+": {
        "trigger": "reverse",
        "action": ("user", "mouse_clock_move_reverse_last_direction", ())
    },
    "^<user.letters_colors>+$": {
        "trigger": "reverse",
        "action": ("user", "mouse_clock_move_reverse_last_direction", ())
    },
    "^clock <user.letters_colors>+$": {
        "trigger": "reverse",
        "action": ("user", "mouse_clock_move_reverse_last_direction", ())
    },
    "^<user.letters_colors>+ clock$": {
        "trigger": "reverse",
        "action": ("user", "mouse_clock_move_reverse_last_direction", ())
    },
    "clock <user.letters_colors>+": {
        "trigger": "reverse",
        "action": ("user", "mouse_clock_move_reverse_last_direction", ())
    },
    "<user.letters_colors>+ clock": {
        "trigger": "reverse",
        "action": ("user", "mouse_clock_move_reverse_last_direction", ())
    },
    # circle answer (clock ring mode)
    "<user.circle_answer>": {
        "trigger": "reverse",
        "action": ("user", "mouse_clock_move_reverse_last_direction", ())
    },
    # tab / shift-tab
    "tab": {
        "trigger": "shift-tab",
        "action": ("actions", "key", ("shift-tab",))
    },
    "shift-tab": {
        "trigger": "tab",
        "action": ("actions", "key", ("tab",))
    },
    # volume up/down
    "volume up": {
        "trigger": "volume down",
        "action": ("actions", "key", ("voldown",))
    },
    "volume down": {
        "trigger": "volume up",
        "action": ("actions", "key", ("volup",))
    },
    # speak history navigation (tag-gated: user.speak_history_active)
    "next": {
        "trigger": "previous",
        "action": ("user", "speak_history_previous", ())
    },
    "previous": {
        "trigger": "next",
        "action": ("user", "speak_history_next", ())
    },
    # window bumping
    "bump left": {
        "trigger": "bump right",
        "action": ("user", "window_bump", ("right",))
    },
    "bump right": {
        "trigger": "bump left",
        "action": ("user", "window_bump", ("left",))
    },
    "widen": {
        "trigger": "narrow",
        "action": ("user", "window_resize", ("narrow",))
    },
    "narrow": {
        "trigger": "widen",
        "action": ("user", "window_resize", ("widen",))
    },
    # reverse command - opposite is to move in original direction
    "reverse": {
        "trigger": "original",
        "action": ("user", "mouse_clock_move_repeat_last_direction", ())
    },
}
