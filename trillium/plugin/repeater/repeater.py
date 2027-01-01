import csv
import time
from pathlib import Path

from talon import Context, Module, actions, resource, scope, speech_system

from ...core.on_phrase.command_logger.command_logger import log_parrot_command
from ...voice_activity import recorder as voice_activity
from . import parrot_logger
from .opposite_mappings import (
    LINE_ENDER_REVERSE_ACTION,
    LINE_ENDER_TRIGGERS,
    REVERSE_MODIFIERS,
    REVERSE_SPECIAL_KEYS,
    opposite_of,
)

# Import parrot_integration to access confidence score
try:
    from ..parrot import parrot_integration
except ImportError:
    parrot_integration = None

mod = Module()
ctx = Context()


@mod.action_class
class Actions:
    def special_key_opposite():
        """Execute the opposite of the last special key press"""
        pass

    def set_next_repeat_action(
        namespace: str,
        action_name: str,
        args: list = None,
        debounce_s: float = 0.0,
    ):
        """Set what action should run on the next repeat sound.

        Call this from any command to override what the pop sound does next.
        The override persists until a new trackable command is spoken.

        Args:
            namespace: Action namespace (e.g., "edit", "key", "user")
            action_name: Action name (e.g., "left", "delete")
            args: List of arguments to pass to the action
            debounce_s: Optional per-override cooldown in seconds. When > 0,
                consuming this override won't fire it again within this window
                — useful for actions that are easy to double-trigger by accident
                (e.g. disambiguation choices). Defaults to 0 (no debounce). The
                last-used timestamp is preserved when the same (namespace,
                action, args) is re-armed, so the cooldown survives re-arms
                across the same logical session.
        """
        global override_repeat_action, override_repeat_debounce_s
        global override_repeat_last_used_at
        new = (namespace, action_name, tuple(args) if args else ())
        if override_repeat_action != new:
            override_repeat_last_used_at = 0.0
        override_repeat_action = new
        override_repeat_debounce_s = float(debounce_s) if debounce_s else 0.0
        actions.user.boolean_print(
            "repeater",
            f"Set next repeat action: {namespace}.{action_name}({args}) "
            + f"debounce_s={override_repeat_debounce_s}",
        )

    def set_next_opposite_action(
        namespace: str,
        action_name: str,
        args: list = None,
        debounce_s: float = 0.0,
    ):
        """Set what action should run on the next opposite sound.

        Call this from any command to override what the cmere sound does next.
        The override persists until a new trackable command is spoken.

        Args:
            namespace: Action namespace (e.g., "edit", "key", "user")
            action_name: Action name (e.g., "right", "undo")
            args: List of arguments to pass to the action
            debounce_s: Optional per-override cooldown in seconds. See
                set_next_repeat_action for semantics. Defaults to 0.
        """
        global override_opposite_action, override_opposite_debounce_s
        global override_opposite_last_used_at
        new = (namespace, action_name, tuple(args) if args else ())
        if override_opposite_action != new:
            override_opposite_last_used_at = 0.0
        override_opposite_action = new
        override_opposite_debounce_s = float(debounce_s) if debounce_s else 0.0
        actions.user.boolean_print(
            "repeater",
            f"Set next opposite action: {namespace}.{action_name}({args}) "
            + f"debounce_s={override_opposite_debounce_s}",
        )

    def clear_repeat_overrides():
        """Clear any programmatically set repeat/opposite overrides"""
        global override_repeat_action, override_opposite_action
        global override_repeat_debounce_s, override_opposite_debounce_s
        global override_repeat_last_used_at, override_opposite_last_used_at
        override_repeat_action = None
        override_opposite_action = None
        override_repeat_debounce_s = 0.0
        override_opposite_debounce_s = 0.0
        override_repeat_last_used_at = 0.0
        override_opposite_last_used_at = 0.0
        actions.user.boolean_print("repeater", "Cleared repeat/opposite overrides")

    def repeater_get_state() -> dict:
        """Get current repeater state for persistence across restarts."""
        state = {}

        if last_repeatable_cmd:
            state["trigger"] = last_repeatable_cmd.trigger
            state["display"] = format_command_for_display(
                last_repeatable_cmd.trigger, last_repeatable_capture
            )

            # Save navigation steps if applicable
            if (
                last_repeatable_cmd.trigger == "go <user.navigation_step>+"
                and last_repeatable_capture
            ):
                steps = []
                for i in range(1, len(last_repeatable_capture)):
                    item = last_repeatable_capture[i]
                    if hasattr(item, "modifier") and hasattr(item, "count"):
                        steps.append({"modifier": item.modifier, "count": item.count})
                if steps:
                    state["navigation_steps"] = steps

            # Save special key if applicable
            if (
                last_repeatable_cmd.trigger == "<user.special_key>"
                and last_repeatable_capture
            ):
                state["special_key"] = str(last_repeatable_capture).strip()

        return state

    def repeater_restore_state(state: dict):
        """Restore repeater state after restart."""
        if not state:
            return

        trigger = state.get("trigger")
        display = state.get("display", trigger)

        # Restore navigation steps
        if "navigation_steps" in state:
            steps = state["navigation_steps"]
            # Set override to perform these navigation steps
            actions.user.set_next_repeat_action(
                "user", "repeater_perform_navigation", [steps]
            )

            # Set opposite to perform reversed steps
            reversed_steps = []
            for step in steps:
                rev_mod = REVERSE_MODIFIERS.get(step["modifier"])
                if rev_mod:
                    reversed_steps.append({"modifier": rev_mod, "count": step["count"]})
            if reversed_steps:
                actions.user.set_next_opposite_action(
                    "user", "repeater_perform_navigation", [reversed_steps]
                )

            actions.user.boolean_print("repeater", f"Restored navigation: {display}")

        # Restore special key
        elif "special_key" in state:
            key = state["special_key"]
            actions.user.set_next_repeat_action("key", key, [])

            # Set opposite if we have a reverse mapping
            opposite_key = REVERSE_SPECIAL_KEYS.get(key)
            if opposite_key:
                actions.user.set_next_opposite_action("key", opposite_key, [])

            actions.user.boolean_print("repeater", f"Restored special key: {key}")

        # Update mode indicator
        try:
            opposite_text = (
                "reverse"
                if "navigation_steps" in state
                or REVERSE_SPECIAL_KEYS.get(state.get("special_key"))
                else ""
            )
            actions.user.mode_indicator_set_command_text(display, opposite_text)
        except Exception:
            pass

    def repeater_perform_navigation(steps: list):
        """Perform navigation steps from a list of dicts."""
        for step in steps:
            modifier = step["modifier"]
            count = step.get("count", 1)

            for _ in range(count):
                if modifier == "wordLeft":
                    actions.edit.word_left()
                elif modifier == "wordRight" or modifier == "word":
                    actions.edit.word_right()
                elif modifier == "left":
                    actions.edit.left()
                elif modifier == "right":
                    actions.edit.right()
                elif modifier == "lineUp":
                    actions.edit.up()
                elif modifier == "lineDown":
                    actions.edit.down()

    def repeater_reverse_spoken():
        """Reverse the last command, asked in words rather than with the cmere sound"""
        with voice_activity.muted():
            actions.user.noise_cmere()

    def repeater_repeat_last() -> bool:
        """Repeat the last command the way the tongue click does, for a trigger that
        is not a sound (the palette page's Repeat button): an armed override first,
        and nothing through an excluded command. The command history records it with
        sound "phone"; the parrot log does not. True when it ran."""
        return repeat_last_repeatable(
            last_repeatable_cmd, last_repeatable_capture, None, sound=PHONE_TRIGGER
        )

    def repeater_reverse_last() -> bool:
        """Run the opposite of the last repeatable command the way the cmere does,
        for the palette page's Reverse button. Logged like `repeater_repeat_last`.
        True when it ran."""
        return opposite(
            last_repeatable_cmd, last_repeatable_capture, None, sound=PHONE_TRIGGER
        )

    def repeater_status() -> dict:
        """What repeat and reverse would act on now, as
        {"repeat": {"label", "rules"}, "reverse": {"label", "rules"}}.

        `label` is what the remote shows on the button ("" when it would do nothing);
        `rules` are the command rules it would run again, for the palette feed's
        denylist check."""
        return describe_status()

    def repeater_sleep_repeat():
        """Sleep-mode repeat: consume only an ARMED override, never the last command.

        Bound from repeater_sleep.talon while sleeping (tongue-click). If no
        override is armed, does nothing — the fallback to the last repeatable
        command is intentionally skipped so sounds can't misfire actions while
        Talon is asleep.
        """
        cmd_to_log = last_repeatable_cmd
        capture_to_log = last_repeatable_capture
        confidence = get_parrot_confidence()
        consumed = _consume_override(
            "repeat", cmd_to_log, capture_to_log, confidence, sound="tongue_click"
        )
        voice_activity.sound("tongue-click", "repeat" if consumed else "none")
        if not consumed:
            actions.user.boolean_print(
                "repeater", "Sleep repeat: no armed override ran"
            )

    def repeater_sleep_opposite():
        """Sleep-mode opposite: consume an ARMED override; otherwise the reverse
        sound is reserved for re-launching pondering.

        Bound from repeater_sleep.talon while sleeping (kitty-cmere). Unlike
        `repeater_sleep_repeat` it never falls back to the *last command* — but
        when no override is armed, the reverse sound's job is to re-enter
        pondering (LINE_ENDER_REVERSE_ACTION), so the hands-free loop stays live.
        """
        cmd_to_log = last_repeatable_cmd
        capture_to_log = last_repeatable_capture
        confidence = get_parrot_confidence()
        if override_opposite_action:
            consumed = _consume_override(
                "opposite", cmd_to_log, capture_to_log, confidence, sound="cmere"
            )
            voice_activity.sound("kitty-cmere", "reverse" if consumed else "none")
            return
        ns, action_name, args = LINE_ENDER_REVERSE_ACTION
        actions.user.boolean_print(
            "repeater",
            f"Sleep opposite: no armed override — re-launching pondering ({ns}.{action_name})",
        )
        voice_activity.sound("kitty-cmere", "reverse")
        getattr(getattr(actions, ns), action_name)(*args)


# Commands to exclude from repeater (raw dictation, etc)
# This will be populated from excluded_commands.csv
excluded_commands_set = set()

# Path to the excluded commands CSV file in the repeater folder
EXCLUDED_COMMANDS_PATH = Path(__file__).parent / "excluded_commands.csv"


def _trigger_key(trigger):
    """Compare triggers without their ^ / $ anchors.

    Talon reports a command's trigger without the anchors its .talon rule has
    (`^pomodoro start$` arrives as `pomodoro start`), while CSV rows are often
    copied from the rule as written. Matching raw strings would let anchored
    rows such as the recall rules miss: those commands would become the repeat
    target and clear the click-to-dictate they arm.
    """
    return (trigger or "").strip().removeprefix("^").removesuffix("$").strip()


def load_excluded_commands(file):
    """Load excluded commands from CSV file"""
    global excluded_commands_set
    excluded_commands_set = set()
    rows = list(csv.reader(file))

    if len(rows) >= 2:
        # Skip header row
        for row in rows[1:]:
            if len(row) == 0:
                continue
            # First column is the command trigger
            command_trigger = _trigger_key(row[0])
            if command_trigger:
                excluded_commands_set.add(command_trigger)

    actions.user.boolean_print(
        "repeater",
        f"Loaded {len(excluded_commands_set)} excluded commands: {excluded_commands_set}",
    )


@resource.watch(str(EXCLUDED_COMMANDS_PATH))
def on_excluded_commands_update(f):
    """Update the set of excluded commands when CSV changes"""
    load_excluded_commands(f)


# Track the last repeatable command separately
last_repeatable_cmd = None
last_repeatable_capture = None

# Override actions that commands can set programmatically
# When set, these take priority over the normal repeat/opposite behavior
# Format: (namespace, action_name, args) e.g. ("edit", "left", ())
override_repeat_action = None
override_opposite_action = None
# Optional per-override debounce window (seconds). 0 disables debounce.
override_repeat_debounce_s: float = 0.0
override_opposite_debounce_s: float = 0.0
# perf_counter() timestamp of the most recent consumption of each override,
# used together with the debounce_s windows above. Reset to 0.0 on arm of a
# DIFFERENT (namespace, action, args) tuple and on clear.
override_repeat_last_used_at: float = 0.0
override_opposite_last_used_at: float = 0.0


# What the palette feed's Repeat and Reverse buttons pass as `sound`.
PHONE_TRIGGER = "phone"


def _log_parrot_action(sound, *args):
    # The parrot log describes mouth-sound events; a button press is not one, so it
    # stays out. The command history (log_parrot_command) still records the run.
    if sound != PHONE_TRIGGER:
        parrot_logger.log_parrot_action(*args)


def should_track_command(command_name):
    """Check if a command should be tracked by the repeater"""
    return _trigger_key(command_name) not in excluded_commands_set


_TRACKABLE_MODES = {"command", "dictation"}


def on_post_phrase(j):
    """Called after every phrase/command is executed"""
    global last_repeatable_cmd, last_repeatable_capture
    global override_repeat_action, override_opposite_action

    # Only track commands in actionable modes — skip sleep, etc.
    modes = scope.get("mode", set())
    if not (_TRACKABLE_MODES & set(modes)):
        return

    # Get the last command that was executed
    try:
        last_cmd, capture = actions.core.last_command()
    except IndexError:
        # No command history yet
        return
    actions.user.boolean_print(
        "repeater",
        f"on_post_phrase: last_cmd={last_cmd.trigger if last_cmd else 'None'}, should_track={should_track_command(last_cmd.trigger) if last_cmd else 'N/A'}",
    )
    if last_cmd and should_track_command(last_cmd.trigger):
        # Clear any programmatic overrides when a new trackable command is spoken
        if override_repeat_action or override_opposite_action:
            actions.user.boolean_print(
                "repeater", "Clearing repeat/opposite overrides due to new command"
            )
            override_repeat_action = None
            override_opposite_action = None
            # Reset associated debounce state alongside the override
            global override_repeat_debounce_s, override_opposite_debounce_s
            global override_repeat_last_used_at, override_opposite_last_used_at
            override_repeat_debounce_s = 0.0
            override_opposite_debounce_s = 0.0
            override_repeat_last_used_at = 0.0
            override_opposite_last_used_at = 0.0
        # Store this as the last repeatable command
        last_repeatable_cmd = last_cmd
        last_repeatable_capture = capture
        actions.user.boolean_print(
            "repeater", f"Stored repeatable command: {last_cmd.trigger}"
        )
        update_mode_indicator_with_last_command(last_cmd, capture)


speech_system.register("post:phrase", on_post_phrase)


def format_command_for_display(command_name, capture=None):
    """Format a command name for display, handling navigation steps"""
    if command_name == "go <user.navigation_step>+" and capture and len(capture) > 1:
        # Build a readable string from navigation steps
        parts = ["go"]
        for i in range(1, len(capture)):
            item = capture[i]
            if hasattr(item, "modifier") and hasattr(item, "count"):
                count_str = str(item.count) if item.count > 1 else ""
                parts.append(f"{item.modifier} {count_str}".strip())
        return " ".join(parts)
    return command_name


def update_mode_indicator_with_last_command(last_cmd, capture):
    """Update the mode indicator with the last command and its opposite"""
    command_name = last_cmd.trigger

    # Format the command for display
    last_text = format_command_for_display(command_name, capture)

    # Check if there's an opposite
    opposite_text = ""
    opposite_mapping = opposite_of(command_name, capture)
    if command_name == "go <user.navigation_step>+":
        opposite_text = "reverse"
    elif opposite_mapping:
        opposite_text = opposite_mapping.get("trigger", "reverse")

    # Debug logging
    actions.user.boolean_print(
        "repeater", f"Command: '{last_text}', Opposite: '{opposite_text}'"
    )

    # Update the mode indicator
    try:
        actions.user.mode_indicator_set_command_text(last_text, opposite_text)
        actions.user.boolean_print(
            "repeater", "Successfully called mode_indicator_set_command_text"
        )
    except Exception as e:
        # Mode indicator might not be loaded
        actions.user.boolean_print("repeater", f"Failed to update mode indicator: {e}")
        pass


ctx.matches = r"""
tag: user.parrot_on
mode: command
mode: dictation
"""

# Acceleration state for rapid repeats
accel_command = None  # Command trigger being accelerated (e.g. "wheel down")
accel_count = 0  # Number of repeats in current window
accel_last_time = 0  # Timestamp of last accelerated action
ACCEL_WINDOW = 1.0  # Seconds before acceleration resets
ACCEL_COMMANDS = {"wheel up", "wheel down"}  # Commands that support acceleration


def get_accel_multiplier(count: int) -> int:
    """Get scroll multiplier based on repeat count. No cap — keeps growing."""
    if count <= 3:
        return 1
    if count <= 6:
        return 2
    if count <= 9:
        return 3
    if count <= 12:
        return 5
    if count <= 15:
        return 8
    return 12


def notify_accel_tier_change(old_mult: int, new_mult: int):
    """Stub for future tier change notification."""
    # TODO: Implement visual/audio feedback (filed as ops ticket)
    pass


def update_accel_state(command: str) -> int:
    """Update acceleration state and return current multiplier."""
    global accel_command, accel_count, accel_last_time
    now = time.time()

    if command in ACCEL_COMMANDS:
        # Check if continuing same command within window
        if command == accel_command and (now - accel_last_time) < ACCEL_WINDOW:
            accel_count += 1
        else:
            accel_command = command
            accel_count = 1
        accel_last_time = now
        multiplier = get_accel_multiplier(accel_count)
        actions.user.boolean_print(
            "repeater", f"Accel: {command} count={accel_count} mult={multiplier}x"
        )
        return multiplier
    # Non-accelerating command resets state
    accel_command = None
    accel_count = 0
    return 1


def execute_accelerated_scroll(command: str, multiplier: int):
    """Execute scroll command with acceleration multiplier."""
    if command == "wheel down":
        actions.user.mouse_scroll_down(multiplier)
        opposite = "wheel up"
    elif command == "wheel up":
        actions.user.mouse_scroll_up(multiplier)
        opposite = "wheel down"
    else:
        return

    # Update mode indicator with multiplier
    try:
        label = f"{command} {multiplier}x"
        actions.user.mode_indicator_set_command_text(label, opposite)
    except Exception:
        pass


def reverse_navigation_steps(capture):
    """
    Reverse navigation steps from a go command capture.
    capture[0] is the word "go"
    capture[1:] are NavigationStep objects with .modifier and .count attributes
    """

    # Extract all NavigationStep objects (skip the "go" word at index 0)
    steps = []
    for i in range(1, len(capture)):
        item = capture[i]
        # Check if it's a NavigationStep object
        if hasattr(item, "modifier") and hasattr(item, "count"):
            # Reverse the modifier
            reversed_modifier = REVERSE_MODIFIERS.get(item.modifier)
            if reversed_modifier:
                # Create a new NavigationStep with reversed modifier, same count
                # Get the NavigationStep class from the item's type
                NavigationStepClass = type(item)
                reversed_step = NavigationStepClass(
                    modifier=reversed_modifier, count=item.count
                )
                steps.append(reversed_step)
            else:
                actions.user.boolean_print(
                    "repeater",
                    f"Warning: No reverse mapping for modifier '{item.modifier}'",
                )

    # Execute the reversed navigation steps
    if steps:
        actions.user.perform_navigation_steps(steps)
        return True
    actions.user.boolean_print("repeater", "No navigation steps to reverse")
    return False


def get_parrot_confidence():
    """Get the last parrot confidence score if available"""
    if parrot_integration and hasattr(parrot_integration, "last_parrot_confidence"):
        return parrot_integration.last_parrot_confidence
    return None


def _run_action(action):
    """Run a `(namespace, action_name, args)` tuple; see OPPOSITES for "key".

    Talon resolves names late, so a name it does not have raises here, when it is called.
    """
    namespace, action_name, args = action
    if namespace == "key":
        actions.key(action_name)
    else:
        getattr(getattr(actions, namespace), action_name)(*args)


def _log_failure(what, reason):
    # Not boolean_print: it mutes the "repeater" tag unless someone is debugging, and the
    # palette page sends people to this line in the Talon log.
    print(f"[repeater] {what} did not run: {' '.join(str(reason).split())}")


def _consume_override(
    kind, cmd_to_log=None, capture_to_log=None, confidence=None, sound=None
):
    """Execute an armed repeat/opposite override, if one is set.

    Shared by the command-mode handlers (`repeat_last_repeatable` / `opposite`)
    and the sleep-mode handlers (`repeater_sleep_repeat` / `repeater_sleep_opposite`).

    Args:
        kind: "repeat" or "opposite" — which override slot to consume.
        cmd_to_log / capture_to_log / confidence: logging metadata captured at
            the action entry point.
        sound: The parrot sound that triggered the action, for logging.

    Returns:
        True if an override ran, False if none was armed, the call was debounced
        or the override's action failed. Callers decide what "no override" means —
        the sleep handlers ignore it (never fall back to the last command).
    """
    global override_repeat_last_used_at, override_opposite_last_used_at
    if kind == "repeat":
        action = override_repeat_action
        debounce_s = override_repeat_debounce_s
        last_used = override_repeat_last_used_at
    else:
        action = override_opposite_action
        debounce_s = override_opposite_debounce_s
        last_used = override_opposite_last_used_at

    if not action:
        return False

    # Per-override debounce: skip if same override was consumed within the
    # configured cooldown window. Default debounce_s=0 disables.
    now = time.perf_counter()
    if debounce_s > 0 and last_used > 0 and (now - last_used) < debounce_s:
        _log_failure(f"{kind} override", f"already ran within {debounce_s}s")
        return False
    if kind == "repeat":
        override_repeat_last_used_at = now
    else:
        override_opposite_last_used_at = now

    namespace, action_name, args = action
    actions.user.boolean_print(
        "repeater", f"Using override {kind} action: {namespace}.{action_name}({args})"
    )
    success = True
    try:
        _run_action(action)
    except Exception as e:
        _log_failure(f"{kind} override {namespace}.{action_name}", e)
        success = False

    # Log the action (logger's schema uses "repeat" / "reverse" as the type)
    log_type = "reverse" if kind == "opposite" else "repeat"
    try:
        _log_parrot_action(
            sound, log_type, cmd_to_log, capture_to_log, success, confidence
        )
        if success:
            log_parrot_command(
                f"{namespace}.{action_name}",
                sound=sound,
                action=log_type,
                confidence=confidence,
            )
    except Exception as e:
        actions.user.boolean_print("repeater", f"Failed to log {kind} action: {e}")
    return success


def repeat_last_repeatable(
    cmd_to_log=None, capture_to_log=None, confidence=None, sound="tongue_click"
):
    """Repeat the last repeatable command (excluding filtered commands)

    Args:
        cmd_to_log: The command to log (captured at action entry point)
        capture_to_log: The capture to log (captured at action entry point)
        confidence: The parrot confidence score (captured at action entry point)
        sound: The parrot sound that triggered this repeat
    """
    # Check if there's a programmatic override set
    if override_repeat_action:
        return _consume_override(
            "repeat", cmd_to_log, capture_to_log, confidence, sound
        )

    # Check what the actual last command was
    try:
        actual_last_cmd, _ = actions.core.last_command()
    except IndexError:
        actions.user.boolean_print("repeater", "No command history yet")
        return False

    if not actual_last_cmd:
        actions.user.boolean_print("repeater", "No command to repeat")
        return False

    success = False
    # If the actual last command is excluded, try to use our stored repeatable command
    if not should_track_command(actual_last_cmd.trigger):
        # The last command was excluded (e.g., prose), so repeat the stored one instead
        if last_repeatable_cmd:
            actions.user.boolean_print(
                "repeater",
                f"'{actual_last_cmd.trigger}' excluded, repeating stored command '{last_repeatable_cmd.trigger}'",
            )
            # Use native repeat if our stored command is still in recent history
            # For now, we'll just inform the user and skip
            actions.user.boolean_print(
                "repeater",
                f"Cannot repeat through excluded command. Last repeatable was: {last_repeatable_cmd.trigger}",
            )
        else:
            actions.user.boolean_print("repeater", "No repeatable command stored")
    else:
        # Last command is not excluded, use native repeat
        success = True
        command_trigger = actual_last_cmd.trigger

        # Check if this is an acceleratable command
        if command_trigger in ACCEL_COMMANDS:
            try:
                multiplier = update_accel_state(command_trigger)
                execute_accelerated_scroll(command_trigger, multiplier)
            except Exception as e:
                _log_failure(f"repeat of {command_trigger!r}", e)
                success = False
        else:
            try:
                actions.core.repeat_phrase(1)
            except Exception as e:
                _log_failure(f"repeat of {command_trigger!r}", e)
                success = False

        # Log the repeat action using the values captured at entry point
        try:
            _log_parrot_action(
                sound, "repeat", cmd_to_log, capture_to_log, success, confidence
            )
            if success:
                display = (
                    format_command_for_display(command_trigger)
                    if command_trigger
                    else ""
                )
                log_parrot_command(
                    command_trigger,
                    display,
                    sound=sound,
                    action="repeat",
                    confidence=confidence,
                )
        except Exception as e:
            actions.user.boolean_print("repeater", f"Failed to log repeat action: {e}")
    return success


def reverse_special_key():
    """Reverse the last special key that was pressed"""
    global last_repeatable_capture
    if not last_repeatable_capture:
        actions.user.boolean_print("repeater", "No special key to reverse")
        return False

    # The capture for <user.special_key> is a string with the key value
    special_key = str(last_repeatable_capture).strip()
    actions.user.boolean_print("repeater", f"Reversing special key: '{special_key}'")

    # Look up the opposite key
    opposite_key = REVERSE_SPECIAL_KEYS.get(special_key)
    if opposite_key:
        actions.user.boolean_print(
            "repeater", f"Pressing opposite key: '{opposite_key}'"
        )
        actions.key(opposite_key)
        return True
    actions.user.boolean_print(
        "repeater", f"No reverse mapping for special key: '{special_key}'"
    )
    return False


def opposite(cmd_to_log=None, capture_to_log=None, confidence=None, sound="cmere"):
    """Execute the opposite of the last repeatable command

    Args:
        cmd_to_log: The command to log (captured at action entry point)
        capture_to_log: The capture to log (captured at action entry point)
        confidence: The parrot confidence score (captured at action entry point)
        sound: The parrot sound that triggered this reverse
    """
    # Check if there's a programmatic override set
    if override_opposite_action:
        return _consume_override(
            "opposite", cmd_to_log, capture_to_log, confidence, sound
        )

    # Use passed-in command or fall back to global
    cmd = cmd_to_log or last_repeatable_cmd
    capture = capture_to_log or last_repeatable_capture

    if not cmd:
        actions.user.boolean_print("repeater", "No repeatable command to reverse")
        return False

    command_name = cmd.trigger
    success = True

    try:
        # Special handling for go navigation commands
        if command_name == "go <user.navigation_step>+":
            if not reverse_navigation_steps(capture):
                _log_failure(f"reverse of {command_name!r}", "no step to reverse")
                success = False
        else:
            opposite_mapping = opposite_of(command_name, capture)
            if opposite_mapping:
                # Check if this is an acceleratable wheel command
                if command_name in ACCEL_COMMANDS:
                    # Get the opposite command name for acceleration state
                    opposite_trigger = opposite_mapping.get("trigger")
                    multiplier = update_accel_state(opposite_trigger)
                    execute_accelerated_scroll(opposite_trigger, multiplier)
                else:
                    _run_action(opposite_mapping["action"])
            elif (
                command_name in LINE_ENDER_TRIGGERS or "dictation_ender" in command_name
            ):
                # Line-ender (lap/bravely/…): no natural opposite. Re-arm the
                # SuperWhisper reverse-sound / pondering listening queue so the
                # reverse double-click chain stays viable after a submit.
                ns, action_name, args = LINE_ENDER_REVERSE_ACTION
                actions.user.boolean_print(
                    "repeater",
                    f"Line-ender '{command_name}' reverse -> re-arm pondering ({ns}.{action_name})",
                )
                getattr(getattr(actions, ns), action_name)(*args)
            else:
                # No reverse action defined for this command — the reverse sound
                # is reserved for re-launching pondering (same as the line-enders,
                # which also have no natural opposite).
                ns, action_name, args = LINE_ENDER_REVERSE_ACTION
                actions.user.boolean_print(
                    "repeater",
                    f"No opposite defined for '{command_name}' — reverse -> re-launch pondering ({ns}.{action_name})",
                )
                getattr(getattr(actions, ns), action_name)(*args)
    except Exception as e:
        _log_failure(f"reverse of {command_name!r}", e)
        success = False

    # Log the reverse action using the values captured at entry point
    try:
        _log_parrot_action(
            sound, "reverse", cmd_to_log, capture_to_log, success, confidence
        )
        if success:
            opposite_trigger = (opposite_of(command_name, capture) or {}).get("trigger")
            log_parrot_command(
                opposite_trigger or command_name,
                sound=sound,
                action="reverse",
                confidence=confidence,
            )
    except Exception as e:
        actions.user.boolean_print("repeater", f"Failed to log reverse action: {e}")
    return success


def _rule_of(cmd) -> str:
    # Talon 0.4.0's CommandImpl has no `trigger`; its rule text is `rule.rule`.
    return str(
        getattr(cmd, "trigger", None)
        or getattr(getattr(cmd, "rule", None), "rule", "")
        or ""
    )


def _action_label(action) -> str:
    """`("user", "pondering_enable", ())` -> "pondering enable"; `("key", "pagedown",
    ())` -> "pagedown"."""
    _, action_name, args = action
    words = [action_name.replace("_", " ")]
    words.extend(str(arg) for arg in args or () if isinstance(arg, (str, int)))
    return " ".join(words)


def describe_status() -> dict:
    """What `repeat_last_repeatable` and `opposite` would do if called now.

    Mirrors their branches without running anything: an armed override wins; repeat
    re-runs Talon's last phrase unless its last command is excluded; reverse runs the
    mapped opposite of the last repeatable command, or re-launches pondering.
    """
    if override_repeat_action:
        repeat = {"label": _action_label(override_repeat_action), "rules": []}
    else:
        try:
            last_cmd, last_capture = actions.core.last_command()
        except IndexError:
            last_cmd, last_capture = None, None
        last_rule = _rule_of(last_cmd) if last_cmd else ""
        if not last_rule or last_rule in excluded_commands_set:
            repeat = {"label": "", "rules": []}
        else:
            try:
                phrase = actions.core.recent_commands()[-1]
            except IndexError:
                phrase = []
            # core.repeat_phrase re-runs every command of the last phrase.
            rules = [_rule_of(cmd) for cmd, _ in phrase] or [last_rule]
            # The rule, never the words: a dictated phrase's text stays off the page.
            label = format_command_for_display(last_rule, last_capture)
            repeat = {"label": label, "rules": rules}

    if override_opposite_action:
        reverse = {"label": _action_label(override_opposite_action), "rules": []}
    elif not last_repeatable_cmd:
        reverse = {"label": "", "rules": []}
    else:
        rule = _rule_of(last_repeatable_cmd)
        mapping = opposite_of(rule, last_repeatable_capture)
        # The same words the mode indicator shows beside the last command.
        if rule == "go <user.navigation_step>+":
            label = "reverse"
        elif mapping:
            label = mapping.get("trigger", "reverse")
        else:
            label = _action_label(LINE_ENDER_REVERSE_ACTION)
        reverse = {"label": label, "rules": [rule]}
    return {"repeat": repeat, "reverse": reverse}


@ctx.action_class("user")
class UserActions:
    def special_key_opposite():
        """Execute the opposite of the last special key press"""
        reverse_special_key()

    def noise_tongue_click():
        # Capture command/capture/confidence at entry point to avoid race condition
        cmd_to_log = last_repeatable_cmd
        capture_to_log = last_repeatable_capture
        confidence = get_parrot_confidence()

        acted = repeat_last_repeatable(cmd_to_log, capture_to_log, confidence)
        voice_activity.sound("tongue-click", "repeat" if acted else "none")

    def noise_cmere():
        # Capture command/capture/confidence at entry point to avoid race condition
        cmd_to_log = last_repeatable_cmd
        capture_to_log = last_repeatable_capture
        confidence = get_parrot_confidence()

        acted = opposite(cmd_to_log, capture_to_log, confidence)
        voice_activity.sound("kitty-cmere", "reverse" if acted else "none")

    def noise_lip_pop():
        voice_activity.sound("lip-pop")
