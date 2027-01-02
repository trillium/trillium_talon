# Live sync after a merge

A change merged to `main` is live only once every computer that runs Talon has loaded it. After each merge, run this
on every computer whose `~/.talon/user/trillium_talon` is a checkout of this repository:

```bash
python3 ~/.talon/user/trillium_talon/.scripts/talon_live_sync.py
```

From another computer, run it over SSH: `ssh <host> python3 ~/.talon/user/trillium_talon/.scripts/talon_live_sync.py`.
Read `result` in its output there: some login shells end an SSH session with status 0 whatever the script returned.

## What it does

1. **Saves local work.** If the checkout has uncommitted files, untracked files that main also has, or commits that no
   remote branch has, it pushes the whole checkout to `rescue/<host>-live-<date>-<time>` on `origin`. It builds that
   commit in a scratch index, so the working tree is not touched. It never resets, cleans or stashes. Files that
   `.gitignore` covers are never pushed, since they can be private and `origin` is public.
2. **Moves to main only when nothing is lost.** For every file the checkout changed since it last shared history with
   `origin/main`, main must already carry that change. It counts as carried when the bytes are the same, when only
   formatting differs (same Python syntax tree, or same text apart from whitespace). For files other than Python, it
   also counts when main has every line the local change added and none it removed. If every change is carried, it
   switches the checkout to `main` at `origin/main`. Otherwise it reports the files in `blocked` and changes nothing.
   Three kinds of file stay in place, unwritten, through the switch: untracked files main does not have
   (`kept_untracked`), uncommitted files that already match main byte for byte (`same_as_main`), such as a feature
   tried live before it was merged, and files main stops tracking and ignores (`kept_on_disk`), such as the parrot
   model and its old backups.
3. **Updates the talon-poll agent.** It installs the checkout's copy when the installed one differs, and starts the
   agent when it is not running ([poll-agent.md](poll-agent.md)). `poll_agent` says which: `current` (same copy,
   running), `installed`, `started: it was not running`, `skipped` (not a Mac) or `failed: ` with the reason. A failure
   does not stop the next step.
4. **Restarts Talon and reads the boot.** When the checkout moved and Talon is running, it calls the repo's
   `restart_talon` action through `~/.talon/bin/repl`. It waits for the new boot to finish and keeps reading
   `~/.talon/talon.log` for `--settle` seconds. Then it compares the boot with the previous one, searching
   `talon.log.1` and later files when the log rotated since. A boot ends at its `Dispatched launch events` line. A
   boot that logs none within 45 seconds of starting, such as one where a user script's `ready` callback hangs, is
   read as it stands and reports `finished` false.

   Talon counts as running when a Talon answers `~/.talon/.sys/repl.sock`, the socket `~/.talon/bin/repl` talks to.
   A test copy of Talon under its own `HOME` has the same process name but a socket of its own, so it does not count.
   With `--start` and no Talon answering there, the sync opens the `Talon.app` that last ran on this home as a new
   instance (`open -n`). Talon names that app in `~/.talon/bin/.resources` at each boot; before any boot it is
   `/Applications/Talon.app`.

   On macOS both ways of opening Talon, `--start` and the `restart_talon` action, pass it `HOME` and nothing else
   from the shell or the Talon they run in, so a token exported there never reaches Talon or the programs it starts.
   macOS adds the login session's variables, including any set with `launchctl setenv`.

5. **Keeps Talon starting at login.** On macOS, Talon starts by itself when the Mac's user logs in only while its own
   login item, `com.talonvoice.TalonLauncher`, is registered. Talon's **Start on Login** menu item registers it. When
   `launchctl print gui/<uid>/com.talonvoice.TalonLauncher` finds no such job, the sync makes the menu item's calls
   inside the running Talon through `~/.talon/bin/repl`, and saves the `startOnLoginPath` setting the menu item saves.
   `start_on_login` says which: `on`, `turned on`, `skipped` (not a Mac), `off: ` when Talon is not running to
   register it (run again with `--start`), or `failed: ` with the reason. A Mac whose Talon was unticked in the menu
   gets it turned on again at its next sync.

The beta and the public release (0.4.0) log a boot with the same lines, but the beta puts `init: ` or `debug: `
before the message and writes `WARN` where the public release writes `WARNING`:

| Line                  | Beta                                              | Public release                              |
| --------------------- | ------------------------------------------------- | ------------------------------------------- |
| Boot start            | `DEBUG init: Talon Version: 0.4.0-1561-9c3d`      | `DEBUG Talon Version: 0.4.0`                |
| Import failure        | `ERROR debug: <module> (<path>) import failed`    | `ERROR <module> (<path>) import failed`     |
| Boot end              | `DEBUG init: Dispatched launch events at 8.3846s` | `DEBUG Dispatched launch events at 2.9785s` |
| Talon's warning count | `WARN init: [!] 81 warning(s) during startup`     | `WARNING [!] 189 warning(s) during startup` |
| Talon's error count   | `ERROR init: [!] 7 error(s) during startup`       | `ERROR [!] 22 error(s) during startup`      |

On Linux it moves the checkout but never restarts or starts Talon. The repo's `restart_talon` action expects Talon in
`~/talon`, which is not where every Linux computer keeps it. A running Talon reloads the changed files on its own.
`result` says whether Talon was running. `--start` is refused there; start Talon from the desktop session
(`docs/linux.md`).

It prints one JSON summary. `result` is `live` when the boot logged its launch line, no module that imported on the
previous boot fails now, and no error after the boot came from drawing code. `boot.errors` and
`boot.previous_boot_errors` give Talon's own count of startup errors for comparison, and `boot.warnings` its count of
warnings. `boot.runtime_errors` lists the errors logged after the boot's end. When `poll_agent` failed,
`result` ends with `the talon-poll agent needs a look`, and when `start_on_login` is `off` or `failed`, with
`Talon does not start at login here`. The exit status is 0 when the checkout is on main, the boot is clean, the agent
did not fail and Talon starts at login.

A boot with no launch line needs a look, whatever else it shows: Talon is running but has not finished loading.
`boot.stalled` lists each callback Talon's watchdog reported stalled before the launch, longest first, with the event
that called it, its thread and how many seconds it had run. `result` names the longest, for example:

```text
the boot needs a look: Talon logged no launch line; the 'ready' callback user.talon-axkit.notification:monitor() stalled 70 s on the loader thread
```

## When it is blocked

Each path in `plan.blocked` holds local work main lacks. The rescue branch keeps the checkout as it was, except for
git-ignored files. Either land that work through a pull request and run the sync again, or check the file yourself. If
main already carries it, run again with `--accept <path>` to take main's version.

A git-ignored local file blocks the move when main tracks a file at its path with other contents, has a folder where
the file is, or has a file where its folder is. Git would overwrite or delete it without a warning. These paths are also
in `plan.ignored_in_the_way`. They exist only on that Mac, so copy one out of the checkout before you accept main's
version if you want to keep it.

## Options

| Option          | Effect                                                                               |
| --------------- | ------------------------------------------------------------------------------------ |
| `--dry-run`     | Fetch and print the plan; push, move and restart nothing                             |
| `--start`       | Restart Talon even when nothing moved, starting it if it is not running (macOS only) |
| `--accept PATH` | Take main's version of a path checked by hand (repeatable)                           |
| `--settle S`    | Seconds to watch the log after the boot (default 20)                                 |
| `--repo PATH`   | Another checkout                                                                     |
