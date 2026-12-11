# Parrot model

Talon follows the parrot trainer's installed model
(`GET /models/installed`, address in the `user.parrot_model_trainer_url` setting, default `http://mini0:8750`):
at start and every `user.parrot_model_poll_seconds` it downloads a new one, checks its sha256, checks the class names
against this Mac's `patterns.json` and `.talon` files, and only then swaps it in and reloads the parrot system.
`patterns.json` is never written. A model that does not fit is refused with one notification.

`model.pkl` and the old backups are still tracked in git for now; a later change stops tracking them once the trainer serves the installed model. `model.previous.pkl` and `model.json` (loaded id and since when) are ignored by git.

Voice: `parrot model` says which model is loaded and since when. `parrot model back` restores `model.previous.pkl`
and stays on it until the trainer installs a different model.
