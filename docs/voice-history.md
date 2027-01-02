# Search what you said

Find anything you said to Talon, or dictated with Handy, OpenSuperWhisper or SuperWhisper, by word, day or app. It all
stays on this Mac: the search opens no network connection, and only your account can read the files. Phrases Talon got
from your phone count as said; phrases a program ran through Talon's `mimic` action do not, so a search leaves them out.

## Commands

| Say                             | What happens                                                                    |
| ------------------------------- | ------------------------------------------------------------------------------- |
| `history search <words>`        | List phrases with those words in that order, newest first                       |
| `history day <day>`             | Keep one day or span: `today`, `yesterday`, `monday`, `last week`, `this month` |
| `history day <month> <number>`  | Keep one date, such as `history day december twenty four` (the latest one)      |
| `history app <name>`            | Keep what you said in one app; part of its name is enough                       |
| `history more` / `history back` | Older or newer phrases                                                          |
| `history copy <number>`         | Copy a listed phrase                                                            |
| `history delete these`          | Count what deleting every phrase the search found would remove                  |
| `history delete confirm`        | Delete what was just counted                                                    |
| `history close`                 | Close the panel (escape, a click outside and 60 seconds work too)               |

`history day` and `history app` narrow the search on screen. With no panel open they list everything from that day or
app. Words match whole words in any case. The dictation apps, except SuperWhisper, do not record which app you dictated
into, so `history app` leaves their phrases out.

The same from a terminal:

```bash
.scripts/voice-history search tomato soup --on "last week" --app chrome
.scripts/voice-history delete tomato --since 2026-12-01 --until 2026-12-31
.scripts/voice-history status      # counts and dates, never words
```

## Set up a Mac

```bash
~/.talon/user/trillium_talon/.scripts/voice-history install
```

This imports everything, then loads `com.trillium.voice-history`, a launchd job that imports every hour and at login.
A search also reads what Talon and Handy wrote since the last import, so it is never behind. The job runs from the
checkout, so a merged change needs no reinstall. A Mac where nobody ran `install` keeps no index, and the commands say
so. `voice-history uninstall` stops the job and keeps the index.

Ideal state: `voice-history status` exits 0, its last import is under an hour old while the Mac is awake, and
`~/data/voice_history/import.log` stays empty.

## What deleting removes

A phrase deleted only from the index would come back with the next import. So a delete covers every place it is kept:

| Place                           | What happens                                                                          |
| ------------------------------- | ------------------------------------------------------------------------------------- |
| `command_history.jsonl`         | The line keeps its time, app and source, which the stream counters read, and no words |
| `recordings/commands`, `parrot` | The phrase's file is deleted                                                          |
| `recordings/**/*.flac`          | The phrase's audio is deleted, since its file name is the phrase                      |
| `scope_probe.phrases.jsonl`     | The line keeps its time and no words                                                  |
| Handy, OpenSuperWhisper         | The entry and its audio are deleted                                                   |
| SuperWhisper                    | The entry is deleted                                                                  |
| The two old `recordings.db`     | The entry is deleted                                                                  |
| The index                       | The entry is deleted                                                                  |

Lines in the two logs are overwritten in place, because Talon may be adding to them. Each database is then compacted,
since SQLite otherwise leaves deleted text in the file. Counting takes about 10 seconds on a 1 GB history.

It does not reach window titles in the probe's logs, a phone's `phone-snippet-*.flac` sounds, a backup, or anything
you pasted or sent elsewhere.

## Privacy

- Each import closes the index's folder, `~/.talon` and the dictation apps' folders to other accounts, by mode and by
  macOS access list. An administrator of the Mac can still override that.
- Words live in the index's `private_text` table only. `import` and `status` never print one.
- `search` answers only in a terminal, and the Talon commands hand their words over a pipe, not as arguments that
  other accounts can list.
- Keep `~/data/voice_history` out of any repository, synced folder or cloud backup.

## Layout

`.scripts/voice_history/`: `importer.py` reads the sources, `query.py` matches and searches, `erase.py` deletes,
`access.py` closes the files, `agent.py` is the launchd job, `db.py` holds the schema. The voice commands are in
`trillium/plugin/voice_history/`. Tests: `.tests/test_voice_history.py`.
