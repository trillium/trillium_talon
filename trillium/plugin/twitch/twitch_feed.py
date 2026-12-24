"""Twitch stream status as the talon-poll agent writes it (docs/poll-agent.md).

Pure Python, no talon import. Talon reads this file instead of calling Helix
itself, so it starts no security or curl process for status.
"""

import json
import os
import time
from datetime import datetime, timezone
from typing import Optional

FEED_PATH = os.path.join(
    os.environ.get("TALON_POLL_DIR", os.path.expanduser("~/.cache/talon-poll")),
    "twitch_status.json",
)
# The agent polls every 30 s; older than this means it is down or failing.
MAX_AGE = 120.0


def read_status(channel: str, path: Optional[str] = None, now=time.time) -> Optional[dict]:
    """The agent's last good reading for `channel`: {"live": bool, "viewers",
    "game", "title", "started_at"}. None when the file is missing, stale, for
    another channel, or the agent's last poll failed."""
    try:
        with open(path or FEED_PATH) as f:
            doc = json.load(f)
        if not doc.get("ok") or doc.get("channel", "").lower() != channel.lower():
            return None
        if now() - float(doc.get("updated", 0)) > MAX_AGE:
            return None
        return doc
    except Exception:
        return None


def format_uptime(started_at: str, now=None) -> str:
    """ISO started_at -> "2h 5m" / "42m"; "" when unparseable."""
    try:
        start = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
        total = int(((now or datetime.now(timezone.utc)) - start).total_seconds())
        hours, rest = divmod(total, 3600)
        return f"{hours}h {rest // 60}m" if hours else f"{rest // 60}m"
    except Exception:
        return ""
