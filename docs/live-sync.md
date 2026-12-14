# Live sync after a merge

A change merged to `main` is live only once every Mac that runs Talon has loaded it. After each merge, run this on
every Mac whose `~/.talon/user/trillium_talon` is a checkout of this repository:

```bash
python3 ~/.talon/user/trillium_talon/.scripts/talon_live_sync.py
```

From another computer, run it over SSH: `ssh <mac> python3 ~/.talon/user/trillium_talon/.scripts/talon_live_sync.py`.
Read `result` in its output there: some login shells end an SSH session with status 0 whatever the script returned.

## What it does

1. **Saves local work.** If the checkout has uncommitted files, untracked files that main also has, or commits that no
   remote branch has, it pushes the whole checkout to `rescue/<host>-live-<date>-<time>` on `origin`. It builds that
   commit in a scratch index, so the working tree is not touched. It never resets, cleans or stashes.
2. **Moves to main only when nothing is lost.** For every file the checkout changed since it last shared history with
   `origin/main`, main must already carry that change. It counts as carried when the bytes are the same, when only
   formatting differs (same Python syntax tree, or same text apart from whitespace). For files other than Python, it
   also counts when main has every line the local change added and none it removed. Untracked files main does not have stay where they are. So do
   files main stops tracking and ignores (`kept_on_disk` in the plan), such as the parrot model and its old backups. If every change
   is carried, it switches the checkout to `main` at `origin/main`. Otherwise it reports the files in `blocked` and
   changes nothing.
3. **Restarts Talon and reads the boot.** When the checkout moved and Talon is running, it calls the repo's
   `restart_talon` action through `~/.talon/bin/repl`. It waits for the new boot to finish and keeps reading
   `~/.talon/talon.log` for `--settle` seconds. Then it compares the boot with the previous one, searching
   `talon.log.1` and later files when the log rotated since. The public Talon release logs no line marking the end
   of a boot, so there a boot counts as loaded 45 seconds after it starts.

It prints one JSON summary. `result` is `live` when no module that imported on the previous boot fails now, and no
error after the boot came from drawing code. `boot.errors` and `boot.previous_boot_errors` give Talon's own count of
startup errors for comparison. The exit status is 0 when the checkout is on main and the boot is clean.

## When it is blocked

Each path in `plan.blocked` holds local work main lacks. The rescue branch keeps the checkout exactly as it was.
Either land that work through a pull request and run the sync again, or check the file yourself. If main already
carries it, run again with `--accept <path>` to take main's version.

## Options

| Option          | Effect                                                                  |
| --------------- | ----------------------------------------------------------------------- |
| `--dry-run`     | Fetch and print the plan; push, move and restart nothing                |
| `--start`       | Restart Talon even when nothing moved, starting it if it is not running |
| `--accept PATH` | Take main's version of a path checked by hand (repeatable)              |
| `--settle S`    | Seconds to watch the log after the boot (default 20)                    |
| `--repo PATH`   | Another checkout                                                        |
