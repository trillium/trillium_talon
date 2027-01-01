# Parrot model

Talon follows the parrot trainer's installed model
(`GET /models/installed`, address in the `user.parrot_model_trainer_url` setting, default `http://mini0:8750`):
at start and every `user.parrot_model_poll_seconds` it downloads a new one, checks its sha256, checks the class names
against this Mac's `patterns.json` and `.talon` files, and only then swaps it in and reloads the parrot system.
`patterns.json` is never written. A model that does not fit is refused with one notification.
When the trainer token file the clips use exists (`user.parrot_clips_trainer_token_file`, default
`~/.config/parrot-trainer/token`), both requests carry its token as `Authorization: Bearer`, which a trainer started
with `--token` requires; the file is read again on every poll and the token is never logged.

`model.pkl` is not tracked in git: it comes from the trainer, and a Mac without one fetches the installed model when Talon
starts. The old backups beside it (`model_backup_2026-01-04.pkl`, `model_backup_2026-01-04_1.pkl`, `october-3.pkl`) are
not tracked either and stay on disk where they are; git history still has them. `model.previous.pkl` and `model.json`
(loaded id and since when) are ignored by git too.

Voice: `parrot model` says which model is loaded and since when. `parrot model back` restores `model.previous.pkl`
and stays on it until the trainer installs a different model.

When to retrain: the mode bar's due cell, `parrot status` and `parrot model install` are described in
`docs/parrot-clips.md`.
