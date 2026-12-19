# Hold dictation open until a tongue click

Say **hold dictation** (command or dictation mode). Talon enters dictation mode and sets the tag
`user.dictation_hold`, which raises `speech.timeout` from 0.3 s to 600 s. Pauses then stay inside one
utterance. Nothing is typed while the window is held. A **tongue click** clears the tag; the timeout
returns to 0.3 s, the window closes within about 0.1 s and Talon types the whole dictation once.

- Code: `trillium/core/dictation_hold.py` (tag, timeout context, click handler), `dictation_hold.talon`.
- Only the setting changes. Never start a second VAD in a live Talon: `Vad.close()` leaves its native
  capture thread running.
- A spoken end word cannot close a held window: the decoder hears nothing until it closes.
- A forgotten hold ends itself after 600 s. Parrot must be on for the click to be heard.
- Checked on the MacBook (Talon 0.4.0-1561, private engines, synthetic speech, 3 s pauses):
  `Conformer D (2025-01-06)` and `fast Conformer D + Whisper` both decode 30, 60 and 90 s windows
  (about 97–99 % word match; 0.7/1.7/3.4 s and 0.7/2.6/6.1 s to text).
