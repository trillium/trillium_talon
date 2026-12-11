# Parrot model

`model.pkl` is not tracked in git. Talon follows the parrot trainer's installed model
(`GET /models/installed`, address in the `user.parrot_model_trainer_url` setting, default `http://mini0:8750`):
at start and every `user.parrot_model_poll_seconds` it downloads a new one, checks its sha256, checks the class names
against this Mac's `patterns.json` and `.talon` files, and only then swaps it in and reloads the parrot system.
`patterns.json` is never written. A model that does not fit is refused with one notification.

Files here (all ignored by git): `model.pkl`, `model.previous.pkl`, `model.json` (loaded id and since when).

Voice: `parrot model` says which model is loaded and since when. `parrot model back` restores `model.previous.pkl`
and stays on it until the trainer installs a different model.
