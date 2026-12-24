#!/bin/bash
# Install, restart, check or remove the talon-poll launchd agent.
# The agent runs from ~/.local/share/talon-poll-agent, outside ~/.talon, so a
# Talon checkout move or live sync never touches it. Re-run `install` after
# this script or talon_poll_agent.py changes. `install` and `status` exit
# non-zero when the agent is not running.
set -euo pipefail

LABEL="com.trillium.talon-poll"
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(dirname "$HERE")"
DEST="$HOME/.local/share/talon-poll-agent"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
CHANNEL="${TWITCH_CHANNEL:-trilliumsmith}"
DOMAIN="gui/$(id -u)"

running() {
    local job
    job="$(launchctl print "$DOMAIN/$LABEL" 2>/dev/null)" &&
        [[ "$job" == *$'\n\tstate = running\n'* ]]
}

# bootout returns while the old process is still stopping, and until launchd has
# removed the job, bootstrap fails with "5: Input/output error". launchd kills a
# process that outlives its 5 s exit timeout, so 15 s covers a slow Mac.
stop_and_wait() {
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    for _ in {1..75}; do
        launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1 || return 0
        sleep 0.2
    done
    echo "$LABEL did not stop within 15 s" >&2
    return 1
}

wait_until_running() {
    for _ in {1..50}; do
        if running; then
            # A program that fails as it starts reads as running for a moment.
            sleep 1
            running && return 0
            break
        fi
        sleep 0.2
    done
    echo "$LABEL is loaded but not running; see $HOME/.cache/talon-poll/agent.log" >&2
    return 1
}

case "${1:-install}" in
install)
    mkdir -p "$DEST" "$HOME/.cache/talon-poll"
    cp "$HERE/talon_poll_agent.py" "$DEST/talon_poll_agent.py"
    cp "$REPO/trillium/plugin/twitch/twitch_auth.py" "$DEST/twitch_auth.py"
    cat >"$PLIST" <<PLIST_EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>/usr/bin/python3</string>
        <string>$DEST/talon_poll_agent.py</string>
        <string>--twitch-channel</string>
        <string>$CHANNEL</string>
    </array>
    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
    </dict>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>ThrottleInterval</key>
    <integer>10</integer>
    <key>StandardOutPath</key>
    <string>$HOME/.cache/talon-poll/agent.log</string>
    <key>StandardErrorPath</key>
    <string>$HOME/.cache/talon-poll/agent.log</string>
</dict>
</plist>
PLIST_EOF
    stop_and_wait
    launchctl bootstrap "$DOMAIN" "$PLIST"
    wait_until_running
    echo "installed $LABEL"
    ;;
uninstall)
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    rm -f "$PLIST"
    echo "removed $LABEL"
    ;;
status)
    launchctl print "$DOMAIN/$LABEL" 2>&1 | head -20 || true
    if ! running; then
        echo "$LABEL is not running" >&2
        exit 1
    fi
    ;;
*)
    echo "usage: $0 {install|uninstall|status}" >&2
    exit 1
    ;;
esac
