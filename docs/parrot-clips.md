# Parrot clips: keep the sounds the model missed

Code: `trillium/plugin/parrot/parrot_clips.py` (logic, no Talon imports), `parrot_clips_send.py` (uploader, no Talon
imports), `parrot_clips_talon.py` (settings + actions), `parrot_clips.talon` (voice), hooks in `parrot_integration.py`.
Tests: `.tests/test_parrot_clips.py`, `.tests/test_parrot_clips_send.py`.

## What it does

- **RAM only.** A fixed ~5 s int16 ring (`user.parrot_clips_buffer_seconds`) is filled from `ParrotSystem.on_audio`.
  Nothing is written continuously. Speech never reaches disk unless a sound event or `parrot missed` fires.
- **Sound events** (frame power >= `user.parrot_clips_power_floor`, 20) save a ~1 s source window plus sidecar, whether or
  not a pattern fired, so rejected near-misses (throttled, or waiting on `detect_after`) are kept.
- **`parrot missed`** / **`parrot missed <sound>`** (e.g. `parrot missed click`) pulls the last
  `user.parrot_clips_missed_seconds` (5) out of RAM and saves it as the sound you _intended_, even if the model never
  registered anything. Sounds: click, tongue click, kitty, pop, lip pop, hiss, shh, oink, clap (folder = model label).
  The saved clip's `start_ms`/`end_ms` come from the sound event (power at or over the floor) that overlaps the window
  and where the model half-heard a command sound (0.2 or more), preferring the named one, padded 30 ms, with
  `segment_from: "event"`. The spoken command's own event is skipped because the model hears it as talking. With no overlapping event it falls back to the loudest energy run
  (`segment_from: "energy"`).
- **`parrot wrong`** marks the last sound that fired as a false fire: the clip of that event gets `false_fire` set to the
  pattern's name as written in `fired` (e.g. `kitty-cmere`; the last command-sound fire when several fired; talking's `suppress_clicks` is ignored). Works while the event is
  still open. The trainer files a confirmed false fire with the negatives.
- **`parrot teach new`** keeps every sound event in the next `user.parrot_clips_teach_seconds` (60) as one unnamed batch
  (`kind: "teach"`, `batch`, files under `teach/<batch>/`), to be named on the trainer's review page. While the batch is
  open the sounds run none of their actions (no repeat, no pondering): the tag `user.parrot_practicing` switches off
  `parrot.talon` and the two `repeater_sleep*.talon` files, and detection goes on, so clips still record what fired. The tag
  clears 2 s after the minute, when a sound begun inside it can no longer fire, or with clips off. A new file with
  `parrot(...)` lines needs `and not tag: user.parrot_practicing` too. Talon's built-in pop noise is not a parrot pattern and
  is not switched off.
- **`parrot practice <sound>`** (the same names as `parrot missed`) is a teach batch with the label known: every sound event
  in the next `user.parrot_clips_teach_seconds` is kept with `kind: "practice"`, `intended` set to the sound and a `batch`
  id, under `practice/<batch>/`. While the batch is open the sounds run none of their actions (no repeat, no pondering): the tag
  `user.parrot_practicing` switches off `parrot.talon` and the two `repeater_sleep*.talon` files, and detection goes on, so
  clips still record what fired. The tag clears on stop, discard or clips off, and otherwise 2 s after the time limit,
  just before the count. Whichever of "parrot teach new" and "parrot practice" was said last decides when it clears.
  An event where `suppress_clicks` fired (talking) stays an ordinary clip. The count is shown
  when the time is up. **`parrot practice stop`** ends it early; the sound events of the spoken "stop" itself are kept in the
  batch if they were already saved and `suppress_clicks` did not fire on them. **`parrot practice discard`** marks every clip
  of the last batch `discarded: true`, stops unsent ones from going, and tells the trainer. It only knows batches started
  since Talon last loaded the clip keeper.
- `parrot clips off` / `parrot clips on`, or `user.parrot_clips_enabled`, is the kill switch. Off frees the ring.

## Store: `~/.talon/parrot_clips/` (`user.parrot_clips_dir`)

```
<sound>/<id>.wav          tight trimmed segment, one folder per model label  -> copy into parrot.py data/recordings/<sound>/
unlabeled/<id>.wav        'parrot missed' with no sound, to name later
_auto/<id>.wav            trimmed segment of automatic event clips (not yet labeled)
_source/<folder>/<id>.wav untouched source window (re-trim from this)
_meta/<id>.json           sidecar
_outbox/<id>.json         records waiting to go without audio (see below)
_fired_audio.json         today's count of fired clips sent with audio, per pattern
```

Sidecar fields: `source_wav, segment_wav, start_ms, end_ms` (relative to the source: from the sound event for a `parrot missed` clip that overlaps one, else the loudest energy onset/offset),
`candidates` (all segments, loudest first), `segment_from` (`event` | `energy`), `confirmed` (false until a review step adjusts start/end), `label`, `intended`,
`intended_but_missed`, `detected_label`, `probabilities` (top 3), `power`, `fired` (patterns), `suppressed`
(`{pattern: throttled | waiting_detect_after}`), `linked_clip`, `timestamp`, `sample_rate`, `kind` (`auto` | `missed` | `teach` | `practice`), `batch`, `near_miss`, `false_fire`, `upload`, `sent_at`,
and when they apply `sidecar_only`, `discarded`.
`parrot missed` also marks the auto clip it overlaps (`intended`, `intended_but_missed`) and copies its model view.
Scoring those flags and a trim/review tool are out of scope.

## Keeping near-misses and sending clips to the trainer

A **near-miss** is an automatic clip where nothing fired and a command sound (not `silence`/`background_noise*`) is in the
top 3 at 0.2 or more, or the top label is a command sound and a trigger was held back. A trigger in `suppressed` alone
does not count: Talon lists every throttled trigger while you talk. Near-misses (`near_miss: true`), named clips, false
fires are pruned after plain automatic clips, and named clips (`parrot missed`, teach, practice, intended, false fire) after near-misses,
so they outlive plain clips past the count and size caps (the age cap still applies). Unsent samples are plain clips.

`parrot_clips_send.py` runs one background thread (never the audio callback) that POSTs JSON `{sidecar, window_wav}` to
`<user.parrot_clips_trainer_url>/inbox`. **Empty URL (the default) means nothing leaves this Mac.** It sends, tagged by
`upload` in the sidecar: `missed`, `near_miss`, `fired` (a command pattern fired; `suppress_clicks` alone does not count),
`teach`, `practice`, and `sample`, a deterministic share
(`user.parrot_clips_send_auto_sample`, default 0.1; 0 = none) of automatic clips where nothing fired, the trainer's
everyday negatives. A clip flagged by `parrot wrong` goes with `false_fire` under id `<id>-wrong`, because the trainer
keeps the first upload of an id. A bearer token is read from `user.parrot_clips_trainer_token_file`
(`~/.config/parrot-trainer/token`) if the file exists; it is never logged. Unsent clips are found again on restart and
sent oldest first, before newer ones; unreachable or 5xx waits 30 s, 2 min, then 5 min; 401, 403 and 404 (token or device not set up) wait the same way; only 400 and 413 mark that one upload
`rejected_plain`/`rejected_wrong` and are not retried. Sent clips get `sent_at` (`sent_wrong_at`). The sidecar sent leaves
out `upload`, `sent_*`, `rejected_*` and the local wav paths.

### Records without audio

A `fired` clip carries its audio for the first 30 clips of each pattern per day. Past that only the sidecar goes, marked
`sidecar_only: true`, so the trainer's count of fires stays exact; the audio stays on this Mac. A discarded practice batch
goes as one record `{id: "<batch>-discard", kind: "discard", batch, intended, timestamp, power: 0, probabilities: [],
fired: []}`. Both are POSTed to `/inbox` as `{sidecar}` with no `window_wav`, and only to a trainer whose `GET /health`
answers `"sidecar_only": true`. Until then they wait in `_outbox/`, which the clip count and size caps do not touch; a
record older than `parrot_clips_max_age_days` is dropped. A trainer without the answer is asked again after 10 minutes.

## When to retrain: the due cell, `parrot status`, `parrot model install`

Code: `trillium/plugin/parrot/parrot_retrain.py` (no Talon imports), `parrot_retrain_fetch.py` (the request, run as a
child process), `parrot_retrain_talon.py`, `parrot_retrain_panel.py`, `parrot_retrain.talon`. Tests:
`.tests/test_parrot_retrain.py`.

The trainer decides when a sound is due (parrot-trainer's `GET /retrain/status`); this side only shows it. The address and
token file are the clip keeper's `user.parrot_clips_trainer_url` and `user.parrot_clips_trainer_token_file`. With no
address nothing is asked and nothing is shown; the token is sent only when its file exists.

- **The mode bar cell.** Asked every 5 minutes. Empty when nothing is due, or the trainer does not answer usably. `kitty
  due` names the due sound (`+1` and so on when more are due: those asking for practice come first). `model ready` means a
  comparison passed and waits for `parrot model install`. The cell sits left of the system graph, or just right of the bar
  when the graph is too wide to leave room.
- **`parrot status`** reads the trainer and shows one line per sound: labeled new clips out of 20, attempts in 7 days,
  strong near-miss share, retries and why it is due. `parrot status close`, escape or a click outside closes it.
- **`parrot model install`** posts to the trainer's `POST /models/install`. The trainer runs its checks; a refusal is
  shown in its words. After an install the model updater (`parrot_model_update.py`, following
  `user.parrot_model_trainer_url`) fetches the model at once and still runs this Mac's own label check.
  `parrot model back` returns to the old one.

Talon never waits on the trainer: each request is one `python3` child that a 1 s cron tick polls, cut off after 15 s for
the status and 120 s for an install.

## Not degrading Talon

The audio callback only copies into the preallocated ring and runs a tiny state machine (`feed`, `tick`, `frame`):
no IO, no segmentation, no growth. One daemon thread owns all wav/JSON writes, segmentation and pruning, fed by a bounded
queue (8); a full queue drops the save. Every callback entry catches and logs. Caps: `parrot_clips_max_mb` (200),
`parrot_clips_max_age_days` (30), `parrot_clips_max_clips` (2000); pruning runs on the worker, auto clips first.
It works from an in-memory index of the clips (rank, sidecar age, size, files) that one scan of `_meta/` fills the first
time it prunes after Talon loads; each save and sidecar update keeps it current, so a save at the cap writes its own
files and reads no other sidecar. Nothing else should write `_meta/` while Talon runs: the index would not see it. In a
lab with 2,000 clips on disk and 40 saves a minute, the worker thread used 11.7% of a core when every save re-read the
folder, and 0.26% with the index (about 4 ms a save; the one scan takes about 0.2 s).
Microbenchmark (`pytest .tests/test_parrot_clips.py -s`): about 16 us per 100 ms chunk to copy, under 1 us for
`tick`+`frame`.

## Unverified live

Hooking `ParrotSystem.on_audio` is by instance attribute; Talon's source is encrypted, so whether the cubeb stream
calls the patched method (rather than a bound method captured at construction) can only be checked live. If `parrot missed`
reports "no audio yet", the tap is not receiving frames.
