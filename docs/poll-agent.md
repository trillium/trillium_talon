# talon-poll agent

Talon no longer starts `herdr tab list`, `security` or `curl` on timers. One small launchd agent (`com.trillium.talon-poll`, same pattern as system-monitor, running outside `~/.talon`) does the polling and writes JSON under `~/.cache/talon-poll/`:

| File                 | Written                                                                                                           | Read by                                                                                                                                                |
| -------------------- | ----------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `herdr_tabs.json`    | every 10 s: `herdr tab list` for this Mac and each enabled `herdr machine list` machine (list re-read every 60 s) | `plugin/recall/herdr_tabs.py` (`read_feed`, used by `refresh_all`, which the 10 s `herdr_tab_voice` cron calls)                                        |
| `twitch_status.json` | every 30 s: Twitch Helix stream status over urllib                                                                | `trillium/plugin/twitch/twitch_feed.py` (the `twitch_stream_status` / `twitch_viewer_count` actions) and talon_hud's `content/twitch_status_poller.py` |

Both files are replaced atomically. The agent reads `twitch_client_id` and the bearer token from the Keychain once at start and again only after a 401 (refreshing through `twitch_auth.refresh_oauth_token`), then backs off 5 minutes on repeated failure. During a backoff the file keeps the error that started it (`no credentials` or `unauthorized`). A herdr machine whose list fails keeps its last tabs with `ok: false`; Talon counts the misses as before and drops the host after `MAX_MISSES`.

Fallback: when the feed is missing or older than 60 s (herdr) / 120 s (Twitch) Talon lists herdr tabs itself (logged once) and the Twitch actions ask Helix once per spoken command. Linux (omarchy) has no agent and keeps that path.

## Install

`.scripts/install_poll_agent.sh install|uninstall|status` copies `talon_poll_agent.py` and `twitch_auth.py` to `~/.local/share/talon-poll-agent/` and loads the plist. `.scripts/talon_live_sync.py` runs it when the installed copies differ or the agent is not running, so a merge reaches every Mac. The Twitch channel is `TWITCH_CHANNEL` at install time (default `trilliumsmith`, as in `trillium/settings.talon`).

`install` replaces a loaded copy: it waits up to 15 s for launchd to remove the old job, because `launchctl bootstrap` fails with exit 5 until then. `install` and `status` exit 0 only when the agent is running.

## Ideal state

- `launchctl print gui/<uid>/com.trillium.talon-poll` shows the job running, one process, near 0% CPU and about 25 MB.
- `~/.cache/talon-poll/herdr_tabs.json` `updated` is under 20 s old; every reachable machine has `ok: true` (an unreachable machine, such as vps01, has `ok: false`).
- `~/.cache/talon-poll/twitch_status.json` `updated` is under 60 s old and `ok` is true, except on mini0.
- mini0 does not stream and its Keychain holds no Twitch sign-in, so its file reads `ok: false` with `error: "no credentials"`. `trillium/plugin/twitch/twitch-mini0.talon` clears `user.twitch_channel` there, so Talon makes no chat connection and asks Helix for nothing. To give mini0 Twitch, put the Keychain items there and delete that file.
- Talon's process list shows no `herdr`, `security` or `curl` children on a timer.
- Log: `~/.cache/talon-poll/agent.log` stays empty.

Tests: `.tests/test_poll_agent.py`, `.tests/test_twitch_feed.py`, the feed cases in `.tests/test_herdr_tabs.py`.
