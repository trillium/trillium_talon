# Voice activity tail and session stats

Counts what you do by voice and shows the totals after a session, such as a stream. It keeps numbers only: no words,
dictation text, command names, app names or window names.

## Commands

| Say                 | What happens                                                      |
| ------------------- | ----------------------------------------------------------------- |
| `voice stats start` | Start a session                                                   |
| `voice stats stop`  | End your own session and show it; a stream's ends with the stream |
| `voice stats show`  | Show the newest session, or today when there is none              |
| `voice stats today` | Show today                                                        |
| `voice stats close` | Close the panel (escape and click outside work too)               |

`broadcast go live` also starts a session, and `broadcast end stream` ends it and shows the panel. A stream's
session and one you start yourself run side by side: ending one leaves the other running, and a new start replaces
only its own kind.

## What is counted

| Kind      | From                                                          | Fields                          |
| --------- | ------------------------------------------------------------- | ------------------------------- |
| command   | each phrase Talon ran outside dictation mode, asleep too      | words, commands, ms, mode       |
| dictation | Handy's history, every 30 s; Talon dictation-mode phrases     | source, words, ms               |
| sound     | each parrot sound, pop and hiss action                        | sound, did                      |
| button    | each press of a Talon `key()` binding (not release or repeat) | key, watched (`:passive` rules) |
| duet      | the script below                                              | words, messages                 |
| session   | start and stop                                                | session, stream                 |

`did` is `repeat`, `reverse`, `scroll`, `finish`, `wake`, `click` or `none`. Sounds that did nothing are shown as
"heard only". The sound that fires on talking (`suppress_clicks`) is never recorded.

A chain joined with "then" counts once, as spoken. Saying "reverse" counts as a command, not as a sound.

Every line has an `origin`. A phrase without audio timing is `mimic` (tests, `mimic`, replays); the totals skip those
and the panel shows how many were left out. Phone receiver speech and sounds are `phone` and count.

A new sound action records itself with `recorder.sound(name, did)`, or `user.voice_activity_sound` from a `.talon`
rule.

## Where it lives

One JSON line per event in `~/.local/state/voice-activity/events-<day>.jsonl`. `handy.json` there holds the last take
counted; the first run starts from the newest take, so older history is not counted. Settings:
`user.voice_activity_enabled` (on) and `user.voice_activity_dir`. A folder under `~/.talon` is refused.

The script reads the default folder; pass `--dir` if you changed the setting.

## Duet and other windows

Duet's words are not on this computer, so they are added by hand or by another program:

```bash
.scripts/voice_stats.py add duet --words 120 --messages 4
.scripts/voice_stats.py summary --since 2026-12-22T14:00 --until 2026-12-22T21:00
```

Counts added after a session has ended need `--at` with a time inside it, or the session shows Duet as not
reported.
