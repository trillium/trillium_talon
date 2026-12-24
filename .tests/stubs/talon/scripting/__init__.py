"""Talon scripting stubs."""


class Executor:
    """Runs a rule's script. Talon's hotkey system calls `run_hotkey` on the instance."""

    def __init__(self):
        self.ran = []

    def run_hotkey(self, hotkey):
        self.ran.append(hotkey)


global_executor = Executor()
