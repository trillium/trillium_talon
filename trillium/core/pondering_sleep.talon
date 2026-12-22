# "pondering" while Talon is asleep. click_to_finish.talon binds it only in
# command and dictation mode. Entered from sleep, the finish returns Talon to
# sleep, not command mode (click_to_finish.py `_entered_from_sleep`).
#
# Not while already pondering: pondering is itself mode:sleep, and the word
# spoken into SuperWhisper must not fire again. Not in deep sleep, which wakes
# only on "wake up and listen". Every clause is `and`'d because same-type
# matchers OR by default (see repeater_sleep.talon).
mode: sleep
and not tag: user.pondering
and not tag: user.deep_sleep
-

# Fully anchored, like the sleep-mode "destroy", so background speech during
# sleep cannot fire it. "pondering <text>" stays awake-only for the same reason.
^pondering$: user.pondering_enable()
