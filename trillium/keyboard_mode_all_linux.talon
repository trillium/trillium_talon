# Linux override: macOS 'cmd' hotkeys are 'super' here (see keyboard_mode_all.talon).
mode: all
os: linux
-

# key(cmd-ctrl-alt-shift-v):
#     text = clip.text()
#     insert(text)

key(super-ctrl-alt-shift-`):
    user.speech_mode_rotate()

key(super-ctrl-alt-shift-m):
    user.hotkey_onboard_mic_speech_rotate()

key(super-ctrl-alt-shift-d):
    menu.open_debug_window()

key(super-ctrl-alt-shift-h):
    user.toggle_phrase_history()

key(super-ctrl-alt-shift-p):
    mimic('talon open rebel')

key(super-ctrl-alt-shift-l):
    print("")
    print("")
    print("")
    print("")
    print("")
    print("")
    print("")
    print("")
    print("")
    print("")
    print("")
    print("")
    print("")
    print("")
    menu.open_log()

# key(cmd-ctrl-alt-shift-tab):
#     sleep(50ms)
#     print("tab")
#     user.switcher_focus_last()
