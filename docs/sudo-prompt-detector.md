# Sudo and keychain prompt detector

Talon watches for sudo, admin, keychain and Touch ID prompts on this Mac and
reports which prompt it is, what program asked and what it asks for. It only
reads: it never types, clicks, presses a button or fills a field.
Code: `trillium/sudo_prompt/`.

## What it reads

Every second (a 1s cron tick, nothing blocks):

- **Apple's prompt windows.** Windows of SecurityAgent (admin and keychain
  prompts) and coreautha (Touch ID prompts). It reads static text and button
  titles through accessibility, never a text field's value, and names the
  prompt from Apple's own wording (`prompt_text.py`, 26 headline templates
  copied from macOS 26.3). An unrecognized SecurityAgent window is still
  reported as "Security prompt" with its first line.
- **authd's log**, for admin and Touch ID prompts. A child `log show` process
  (non-blocking, like `quota_panel`) reads the last 5 minutes of authd lines
  and names the program path, its process ID and the right asked for
  (`authd_log.py`).
- **Terminal sudo.** A sudo process with no child for a second is waiting at
  "Password:" (`sudo_procs.py`, libproc), unless `ps` shows it stopped
  (Ctrl-Z) or outside its terminal's foreground: then it reads nothing, and
  its prompt is reported closed. It reports sudo's command line (at
  most 300 characters), the program that ran sudo, the folder and the terminal
  app. Processes above it are reported by program name only, never their
  arguments.

## What it reports

Each prompt is reported when it opens, when authd names its program, and when
it closes:

- a line in the Talon log: `[sudo_prompt] open: Terminal sudo | asked by ... | asks for ...`
- a JSON line in `~/.talon/sudo_prompts.jsonl` (`event` is open, named or closed)
- a notice on screen (`user.notify`, level 4) while it is open, for example
  `Terminal sudo: Python asks for a refresh of your sudo sign-in (sudo -v)`

Each report has a `key`: `sudo:<pid>` or `window:<pid>:<window id>`. The
grantor (`docs/sudo-grantor.md`) finds a prompt by it.

Actions: `user.sudo_prompts_open()` returns the open prompts;
`user.sudo_prompts_show()` prints them and shows the newest again.

Settings: `user.sudo_prompt_detector_enabled` (default on),
`user.sudo_prompt_detector_notify` (default on).

## Checks

- Tests: `.tests/test_sudo_prompt.py`, on real readings from this Mac in
  `.tests/fixtures/sudo_prompt/`. One test scans the package for any typing,
  clicking, pressing or field-writing call.
- Live: with Talon running, `python3 .tests/lab/sudo_prompt_live_check.py`
  opens `sudo -k -v` in a hidden terminal, waits for the detector's open
  report, closes the terminal without typing and waits for the closed report.

## Notes

- This Mac's sudoers has `NOPASSWD: ALL`, so terminal sudo only asks for a
  password for `sudo -v` (verifypw defaults to all). The live check uses it.
- `log` is a zsh builtin; the detector runs `/usr/bin/log`.
- A sudo at its prompt ignores Ctrl-C and TERM; closing its terminal ends it.
