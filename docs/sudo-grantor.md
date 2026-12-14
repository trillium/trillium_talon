# Sudo and keychain prompt grantor

When the detector (`docs/sudo-prompt-detector.md`) finds a sudo, admin or
keychain prompt, the grantor offers to type your saved password into it. It
types only after you consent to that one prompt, by voice or with a click.
Code: `trillium/sudo_grantor/`.

## Use it

1. Turn it on: `sudo_grantor_on.talon` sets `user.sudo_grantor_enabled = 1`
   (the setting defaults to off).
2. Save your password once: say **grantor password save**. Two hidden-answer
   dialogs ask for it; both entries must match. Talon keeps it only
   encrypted, in `~/.config/talon-sudo-grantor/password.sealed` (mode 600).
   The key that opens it is made inside this Mac's Secure Enclave, never
   leaves it, and works only after your Touch ID, Apple Watch or login
   password, each time it is used. No keychain item is used, and the sealed
   file opens on no other Mac. After sealing, Talon asks the Secure Enclave to
   use the key without you, showing nothing; the password is kept only when
   it refuses. The first save builds the small helper that talks to the
   Secure Enclave (`se_helper.swift`, with `swiftc`, into
   `~/.config/talon-sudo-grantor/bin/`); a changed helper source is built
   again and still opens the saved password.
3. When a prompt opens, a panel names it: which prompt, who asks and what for.
   Say **prompt grant** or click **Grant**, then confirm with Touch ID, to
   type the password into that prompt once. Say **prompt dismiss** or click
   **Dismiss** to hide the panel; the prompt itself is left alone. A grant
   applies only to the prompt the
   panel showed, and only once the panel has shown it for a second: a click
   carries that prompt's key and open time, and a spoken grant takes the
   prompt on the panel.
   A spoken grant counts only when **prompt grant** is the whole phrase,
   freshly said (a `pre:phrase` hook marks each phrase, and a phrase grants
   once). Talon's repeats never grant: a parrot tongue click, "twice",
   "repeat that" or an ordinal runs the last command again without saying
   it. Both phrases are also on the repeater's exclusion list
   (`trillium/plugin/repeater/excluded_commands.csv`), and the palette feed
   (`POST /execute`, `/inject`) refuses them and the `grantor password`
   commands (`palette_feed/denylist.py`).
4. Say **grantor password forget** to delete the sealed password. Deleting
   `~/.config/talon-sudo-grantor` removes the helper too.

## What one grant does

In this order (`grant_core.py`):

1. Checks the prompt is the one offered: same key, same open time.
2. Checks the keys would land in it, and stops there if not, without reading
   the password:
   - terminal sudo (`focus_rules.py`): the sudo still waits (running, not
     stopped with Ctrl-Z, and in its terminal's foreground: `ps` state with
     `+` and no `T`), the app in front holds the sudo, and that terminal app
     says its focused tab or pane is on the sudo's tty. WezTerm says it
     through `wezterm cli`, Terminal and iTerm2 through AppleScript (`tty of
     selected tab of front window`, `tty of current session of current
     window`). After it answers, the app in front is read again and must be
     the same, and the focused element must be the terminal view, not a find
     bar or another text field: `AXTextArea` in Terminal and iTerm2,
     `AXWindow` in WezTerm, which exposes no view of its own. Any other
     terminal is refused: the text on screen cannot prove which prompt it is.
     A sudo run by a program with no terminal window, such as an agent, is
     refused for the same reason;
   - Apple's prompt windows (`focus_live.py`): finds the password field,
     presses "Use Password…" when Touch ID hides it, focuses the window and
     the field, and confirms the focused element is that field.
3. Opens the saved password. macOS shows its Touch ID window, naming the
   reason "type your saved password into the prompt you granted"; your
   touch, Apple Watch or login password opens it. Cancel, a failed touch or
   60 seconds without an answer types nothing, and the prompt can be granted
   again. The panel shows that Touch ID window as a prompt with no Grant.
4. Checks the focus again, because the Touch ID window can take it. A
   terminal is brought back in front only from Talon's panel or the Touch ID
   window, never from an app you moved to.
5. Types it with native key presses (`typist.py`, `talon.ctrl.key_press`, one
   per character; `-` is a Quartz key event because Talon's key parser cannot
   name it) and presses Return. Before each key and before Return it checks
   the focus is still there; in a terminal it repeats the whole terminal
   check, first pressing Ctrl-U once to clear what a stopped try left at the
   prompt. In a window it reads the field's character count, never its value:
   the field must be empty before typing and hold exactly the password's
   length after, or Return is not pressed. A count it cannot read also stops
   it.
6. Watches the prompt: when the detector no longer reports it, the grantor
   records `closed_after_typing`, not acceptance, because a cancel closes a
   prompt too. Still open 4 seconds after Return means a wrong password or
   keys that did not arrive.

One consent answers one prompt once. Another prompt, or another try at the
same prompt, needs another consent; after 3 tries on one prompt it stops.
A Touch ID prompt with no password field gets no Grant: only your finger can
answer it.

## What it never does

- The password never goes through Talon actions (`actions.insert`,
  `actions.key`), the clipboard, a command line, a file or a log. The save
  dialog runs `osascript` with its script on stdin; the password comes back
  on its stdout pipe. The Secure Enclave helper gets the password on its
  stdin and gives it back on its stdout pipe; it is never the helper's
  argument or in its error text, and the helper writes it nowhere except
  sealed.
- Records name the prompt and what happened, never what was typed: the Talon
  log (`[sudo_grantor] ...`) and `~/.talon/sudo_grants.jsonl` (`offered`,
  `consent`, `not_consent`, `refused`, `typed`, `closed_after_typing`,
  `still_open`, `failed`, `ignored`, `withdrawn`, `dismissed`).
  `not_consent` is a grant that did not count: a repeat, or a prompt shown
  for less than a second.
- An error while typing is reported without its text.
- It does not type when Caps Lock is on, or when the password has a character
  no key press can type on the current keyboard layout (the save refuses
  such a password).

## Limits

- Each grant asks for Touch ID, and so do the leak check and the argument
  check, which need the password to search for it.
- Touch only right after you said **prompt grant** or clicked **Grant**.
  Any program running as you can copy the sealed file and ask the Secure
  Enclave to open it, and macOS then shows its own Touch ID window with that
  program's reason; your touch would give it the password. A program that can
  change Talon's code or the helper in `~/.config/talon-sudo-grantor/bin/`
  can likewise take the password at your next touch. Without a touch the
  password stays sealed.
- WezTerm draws its search and copy overlays inside its window, where
  accessibility cannot see them; with one open on the sudo's pane, the keys
  would go to the overlay. Close it before granting.

## Settings

- `user.sudo_grantor_enabled` (default off).
- `user.sudo_grantor_post_to_app` (default off): when on, keys are posted to
  the prompt's app process instead of the focused app.

## Checks

- Tests: `.tests/test_sudo_grantor.py`, on the detector's real readings in
  `.tests/fixtures/sudo_prompt/`. The focused-tab readers run against
  stand-in `wezterm` and `osascript` programs that print recorded answers.
  One test scans the package for typing through Talon actions, the
  clipboard or the `security` command. The store runs against a stand-in
  helper that logs its arguments and stdin. On a Mac, two tests run the real
  helper on the Secure Enclave: a saved password is sealed, mode 600 and
  refused without you, and a helper built without the Touch ID rule is caught
  by that check. Neither opens the password, which would show Touch ID.
- Leak check: `user.sudo_grantor_leak_check(extra_paths, wezterm_panes)`
  asks for Touch ID, then searches the Talon logs, both prompt records,
  shell history files and the named WezTerm panes for the saved password, and
  returns found or not found per place, never the password.
- Live trial (once, after the review passes, with you at the Mac):
  1. Save the password under the argument check; Talon reports it sealed
     and refused without you.
  2. Grant one prompt by voice and one by click, each confirmed with Touch
     ID; a third gets no consent. Cancel the Touch ID window on one grant:
     nothing is typed, and the next grant works.
     After the voice grant, a tongue click and "twice" with the next prompt
     on the panel type nothing, and the palette feed refuses "prompt grant".
  3. `sudo -k -v` in a WezTerm tab, in a Terminal window and in an iTerm2
     window: each is typed into and exits 0.
  4. A scripted tab switch while the password is being typed: typing stops
     and Return is not pressed.
  5. Refusals with nothing typed and no Touch ID asked: a sudo in a hidden
     terminal, a sudo held by a program with no terminal window, a sudo
     suspended with Ctrl-Z (the detector closes its prompt), and a sudo whose
     Terminal window has its find bar open.
  6. Apple's admin prompt and a keychain prompt for a throwaway item.
  7. The leak check and the argument check, each after Touch ID, find the
     password nowhere.
- Argument check: `user.sudo_grantor_argv_watch_start()` reads every
  process's command line (`ps -axww`) four times a second into Talon's memory;
  `user.sudo_grantor_argv_watch_stop()` asks for Touch ID, searches them for
  the saved password, drops them and returns the sample count and found or
  not found. `ps` shows
  the full command line of your own processes and only the name of other
  users' processes. Talon's cron thread can be held up by other scripts, so
  a process that lives under a second can be missed.
