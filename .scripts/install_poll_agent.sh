#!/bin/bash
# Install, restart, check or remove the talon-poll launchd agent.
# The agent runs from ~/.local/share/talon-poll-agent, outside ~/.talon, so a
# Talon checkout move or live sync never touches it. Re-run `install` after
# this script or talon_poll_agent.py changes.
set -euo pipefail

LABEL="com.trillium.talon-poll"
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(dirname "$HERE")"
DEST="$HOME/.local/share/talon-poll-agent"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
CHANNEL="${TWITCH_CHANNEL:-trilliumsmith}"
UID_="$(id -u)"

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
    launchctl bootout "gui/$UID_/$LABEL" 2>/dev/null || true
    launchctl bootstrap "gui/$UID_" "$PLIST"
    echo "installed $LABEL"
    ;;
uninstall)
    launchctl bootout "gui/$UID_/$LABEL" 2>/dev/null || true
    rm -f "$PLIST"
    echo "removed $LABEL"
    ;;
status)
    launchctl print "gui/$UID_/$LABEL" 2>&1 | head -20
    ;;
*)
    echo "usage: $0 {install|uninstall|status}" >&2
    exit 1
    ;;
esac
