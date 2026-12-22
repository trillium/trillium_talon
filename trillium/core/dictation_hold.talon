mode: command
mode: dictation
-

# Hold the window open (no 0.3 s cut) until a tongue click, then type it all.
^hold dictation$: user.dictation_hold_start()
