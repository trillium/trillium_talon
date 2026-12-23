import subprocess

from talon import Context, Module, actions, app, imgui

# [
#     'None',
#     'System Default',
#     'MacBook Pro Microphone',
#     'trillium’s iPhone Microphone',
#     'Wireless GO II RX',
#     'USB Audio CODEC '
# ]

mod = Module()
ctx = Context()
# The OpenSuperWhisper sync below shells out to a Mac-only binary, so this context is macOS-only.
# Other operating systems get Talon's own set_microphone; per-OS behaviour lives in override files
# next to this one (for example change_mic_linux.py).
ctx.matches = r"""
os: mac
"""

# lock = threading.Lock()
start_time = None
current_duration = None
notify_type = None
pause_time = None
finished = False
cancel_job = None
microphone_name = ""


# TODO: Better placement
@imgui.open(y=68, x=5)
def gui(gui: imgui.GUI):
    global microphone_name
    gui.text(f"Microphone: {microphone_name}")


def announce_microphone(mic: str):
    global microphone_name
    # gui.show()
    microphone_name = mic
    actions.sound.set_microphone(microphone_name)
    # cron.after("3s", gui.hide)


# Hook the built-in action itself rather than duplicating the OpenSuperWhisper
# sync at every call site (change_mic.py's own commands, plus
# microphone_selection_overlay.py's "microphone pick <N>" picker) — this way
# ANY caller of actions.sound.set_microphone, present or future, stays in
# sync with OpenSuperWhisper and Handy. Previously only announce_microphone() above did
# this, so switching mics via the overlay picker silently skipped it.
@ctx.action_class("sound")
class SoundActions:
    def set_microphone(name: str):
        actions.next(name)
        if name and name.lower() != "none":
            subprocess.Popen(
                ["/Users/trilliumsmith/.local/bin/osw", "mic", name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            # Keep Handy listening to the same microphone as Talon.
            subprocess.Popen(
                [
                    "/Applications/Handy.app/Contents/MacOS/handy",
                    "mic",
                    "default" if name == "System Default" else name,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )


@mod.action_class
class Actions:
    def mic_main():
        """Switch to the main microphone"""
        global microphone_name
        mics = actions.sound.microphones()
        print(mics)
        if "RØDE Connect Stream" in mics:
            announce_microphone("RØDE Connect Stream")
        elif "Wireless GO II RX" in mics:
            announce_microphone("Wireless GO II RX")
        elif "USB Audio CODEC " in mics:
            announce_microphone("USB Audio CODEC ")
        else:
            app.notify("Error")
        actions.user.sound_microphone_enable_event()

    def mic_onboard(speech_control: str = "toggle"):
        """Switch to MacBook Pro Microphone. speech_control: 'toggle' (default) or 'mic_only'."""
        active_mic = actions.sound.active_microphone()
        if (
            speech_control == "toggle"
            and actions.speech.enabled()
            and active_mic == "MacBook Pro Microphone"
        ):
            actions.speech.disable()
        else:
            announce_microphone("MacBook Pro Microphone")
            actions.user.sound_microphone_enable_event()
            if speech_control == "toggle" and actions.speech.enabled() is False:
                actions.speech.enable()

    def mic_rotate_core_microphones():
        """Switch between core microphones: Onboard, Rode System"""
        active_mic = actions.sound.active_microphone()
        print("Switch between core microphones: Onboard, Rode System")
        if active_mic == "RØDE Connect Stream":
            actions.user.mic_onboard()
        elif active_mic == "MacBook Pro Microphone":
            actions.user.mic_main()
        else:
            actions.user.mic_onboard()
        actions.user.sound_microphone_enable_event()

    def hotkey_onboard_mic_speech_rotate():
        """Hotkey action: switch to onboard mic, or rotate speech mode if already onboard."""
        active_mic = actions.sound.active_microphone()
        if active_mic != "MacBook Pro Microphone":
            announce_microphone("MacBook Pro Microphone")
            actions.user.sound_microphone_enable_event()
            if actions.speech.enabled() is False:
                actions.speech.enable()
        else:
            actions.user.speech_mode_rotate()

    def mic_none():
        """Switch to no microphone"""
        announce_microphone("None")
        actions.user.sound_microphone_enable_event()

    def hide_gui():
        """Switch to no microphone"""
        gui.hide()

    def mic_keyboard_toggle_action():
        """Switch to no microphone"""
        active_mic = actions.sound.active_microphone()
        announce_microphone("None")
        announce_microphone(active_mic)

    # skipped because they have no matching declaration
