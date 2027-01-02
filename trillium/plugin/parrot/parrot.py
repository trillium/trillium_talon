from talon import Context, Module, actions

from ...voice_activity import recorder as voice_activity

mod = Module()
state = {}
cron_jobs = {}
callbacks = {}
shush_start: float = 0

# Define the parrot_on tag
mod.tag("parrot_on", desc="Enable parrot noise detection")

# Context for toggling parrot on/off (always active)
toggle_ctx = Context()

# Context for parrot noise handlers (only active when parrot is on)
ctx = Context()
ctx.matches = r"""
tag: user.parrot_on
"""


@ctx.action_class("user")
class UserActions:
    def noise_lip_pop():
        print("🎵 DETECTED: lip-pop")
        voice_activity.sound("lip-pop")

    def noise_tongue_click():
        print("🎵 DETECTED: tongue-click -- repeat")
        voice_activity.sound("tongue-click")

    def noise_cmere():
        print("🎵 DETECTED: kitty-cmere")
        voice_activity.sound("kitty-cmere")

    def noise_suppress_clicks():
        # fires many times a minute while talking: a print here fills talon.log
        pass

    def noise_hiss():
        print("🎵 DETECTED: hiss")
        voice_activity.sound("hiss")

    def noise_piggy_oink():
        print("🎵 DETECTED: piggy-oink")
        voice_activity.sound("piggy-oink")

    def noise_shh():
        print("🎵 DETECTED: shh")
        voice_activity.sound("shh")

    def noise_clap():
        print("🎵 DETECTED: clap")
        voice_activity.sound("clap")


@mod.action_class
class Actions:
    def noise_lip_pop():
        """Lip pop noise"""
        pass

    def noise_tongue_click():
        """Tongue click noise"""
        pass

    def noise_cmere():
        """Kitty c'mere noise"""
        pass

    def noise_suppress_clicks():
        """Speech detected (suppresses clicks)"""
        pass

    def noise_hiss():
        """Hiss noise"""
        pass

    def noise_piggy_oink():
        """Piggy oink noise"""
        pass

    def noise_shh():
        """Shh noise"""
        pass

    def noise_clap():
        """Clap noise"""
        pass

    def parrot_enable():
        """Enable parrot noise detection"""
        toggle_ctx.tags = ["user.parrot_on"]

    def parrot_disable():
        """Disable parrot noise detection"""
        toggle_ctx.tags = []

    def parrot_toggle():
        """Toggle parrot noise detection"""
        if "user.parrot_on" in toggle_ctx.tags:
            actions.user.parrot_disable()
        else:
            actions.user.parrot_enable()
