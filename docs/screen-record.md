# Screen recording for X

`trillium/screen_record/` records the main display and your voice, then puts an MP4 that X accepts on the clipboard.

| Say            | What happens                                                                                                                                  |
| -------------- | --------------------------------------------------------------------------------------------------------------------------------------------- |
| `record start` | A high bell and a two-second notice; recording begins about half a second later.                                                              |
| `record stop`  | A "Saving…" notice; a second or two later a low bell and a notice naming the file. The file is on the clipboard: press Cmd+V in X's post box. |

The commands are macOS only and work in command mode.

## What it records

- **Screen:** the main display (avfoundation's `Capture screen 0`), with the cursor.
- **Voice:** the microphone Talon is listening on (`sound.active_microphone`). When Talon's microphone is
  `System Default` or `None`, or avfoundation cannot open it, the system default input is used instead and a
  notice says so.
- The spoken "record stop" is cut from the end, using Talon's word timing. A mimicked `record stop` has no timing,
  so nothing is cut.

## The file

Saved in `~/Movies/Talon recordings/` as `<date> <time>.mp4`. The settings follow X's media best practices
(docs.x.com, read 2026-12-23):

| Property | Value                                                                        |
| -------- | ---------------------------------------------------------------------------- |
| Video    | H.264 High, no B-frames, YUV 4:2:0, progressive, square pixels, 30 fps       |
| Size     | The screen scaled to fit 1280x1024; the MacBook's 3456x2234 becomes 1280x828 |
| Audio    | AAC LC, stereo, 48 kHz, 128 kb/s                                             |
| Layout   | faststart (the index is before the media)                                    |
| Limits   | Stops by itself at 20 minutes or near 512 MB, X's limits without Premium     |

While recording, `<date> <time> capture.mp4` grows beside it: a fragmented MP4, playable even if Talon quits
mid-recording. A normal stop replaces it with the final file.

## How it works

`record_core.Recorder` runs everything as child processes of Talon, polled by a 250 ms cron tick only while a
recording runs or is saving: ffmpeg (avfoundation input, VideoToolbox scaling and encoding), then ffprobe for the
capture's length, an ffmpeg stream copy that trims and writes the faststart MP4, and `osascript` (JavaScript for
Automation) that writes the file to the clipboard the way Finder's Copy does (`public.file-url` and
`NSFilenamesPboardType`). Talon's `clip.MimeData.urls` writes only `public.url`, which browsers paste as text.

ffmpeg is looked up on `PATH`, then in `/opt/homebrew/bin`, `/usr/local/bin` and the nix-darwin profile
directories, because Talon's own `PATH` has none of them.

## Permissions

ffmpeg is Talon's child, so macOS checks Talon's grants. `record start` checks both first; a missing one opens
its System Settings pane, plays the failure sound and names the setting:

- System Settings > Privacy & Security > Screen & System Audio Recording > Talon
- System Settings > Privacy & Security > Microphone > Talon

## Limits

- A Talon reload during a recording loses track of ffmpeg; it keeps recording until its 20-minute cap, and the
  `capture.mp4` file is still playable.
- An ultra-wide main display wider than 3:1 makes a video X refuses (X's aspect limit is 1:3 to 3:1).
