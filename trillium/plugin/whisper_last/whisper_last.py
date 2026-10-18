from talon import Module, actions

from . import whisper_data

mod = Module()


@mod.action_class
class Actions:
    def whisper_last():
        """Paste OpenSuperWhisper's most recent transcription (for when auto-paste misfires)."""
        text = whisper_data.get_latest_transcription()
        if text:
            actions.user.paste_transient(text)
