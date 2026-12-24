# mini0 does not stream and its Keychain holds no Twitch sign-in. With no
# channel, Talon here makes no chat connection and asks Helix for no stream
# status, instead of retrying both on timers (docs/poll-agent.md).
hostname: mini0
-

settings():
    user.twitch_channel = ""
