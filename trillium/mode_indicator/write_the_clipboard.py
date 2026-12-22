from talon import Context, Module, actions, clip

mod = Module()
ctx = Context()


@mod.action_class
class Actions:
    def write_the_clipboard():
        """Writes the clipboard to the active window"""


@ctx.action_class("user")
class UserActions:
    def write_the_clipboard():
        """Writes the clipboard to the active window"""
        text = clip.text()
        actions.insert(text)
