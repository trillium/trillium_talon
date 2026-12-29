"""Twitch authentication helpers: keychain access, OAuth token management, HTTP requests.

Secrets never go in a child process's arguments, which any local user can read
with ps: curl reads headers and bodies as a config file on stdin, and security
reads keychain writes as commands on stdin.
"""

import json
import subprocess
from urllib.parse import urlencode

_KEYCHAIN_ACCOUNT = "talon_chat_assistant"
TOKEN_URL = "https://id.twitch.tv/oauth2/token"

# Seconds one Twitch request may take. Talon's timer thread runs these calls
# (talon_hud's stream poller) and also hands finished phrases to the speech
# engine, so while curl waits no voice command runs. With no limit curl waits up
# to 300 s for a connection. The subprocess timeout catches a curl that
# overruns its own limit; 28 is curl's exit code for a timeout.
CURL_MAX_TIME = 5
_CURL_KILL_GRACE = 2

# security -i reads each command into a 4096-byte buffer; a longer line is cut
# and its remainder runs as a second command (SecurityTool/macOS/security.c).
_SECURITY_MAX_LINE = 4000


def keychain_get(service: str) -> str:
    """Read a value from macOS keychain."""
    result = subprocess.run(
        [
            "security",
            "find-generic-password",
            "-s",
            service,
            "-a",
            _KEYCHAIN_ACCOUNT,
            "-w",
        ],
        capture_output=True,
        text=True,
    )
    return result.stdout.strip() if result.returncode == 0 else ""


def _security_quote(arg: str) -> str:
    """Quote one argument for a `security -i` command line."""
    if any(c in arg for c in "\n\r\0"):
        raise ValueError("security -i arguments cannot hold line breaks or NUL")
    return '"' + arg.replace("\\", "\\\\").replace('"', '\\"') + '"'


def keychain_set(service: str, value: str):
    """Write a value to macOS keychain (delete then add)."""
    account = _security_quote(_KEYCHAIN_ACCOUNT)
    lines = [
        f"delete-generic-password -s {_security_quote(service)} -a {account}",
        f"add-generic-password -a {account} -s {_security_quote(service)}"
        + f" -w {_security_quote(value)}",
    ]
    if any(len(line) > _SECURITY_MAX_LINE for line in lines):
        raise ValueError("keychain value too long for security -i")
    # security -i drops a last line with no newline, so every line ends in one.
    subprocess.run(
        ["security", "-i"],
        input="".join(line + "\n" for line in lines),
        capture_output=True,
        text=True,
    )


def _curl_quote(value: str) -> str:
    """Quote one value for a curl config file (curl --config)."""
    escapes = {
        "\\": "\\\\",
        '"': '\\"',
        "\n": "\\n",
        "\r": "\\r",
        "\t": "\\t",
        "\v": "\\v",
    }
    return '"' + "".join(escapes.get(c, c) for c in value) + '"'


def _curl(
    url: str, method: str, headers: dict = None, data: str = None
) -> subprocess.CompletedProcess:
    """Run curl with headers and body in a config file on stdin, off its argv."""
    config = [
        f"header = {_curl_quote(f'{k}: {v}')}" for k, v in (headers or {}).items()
    ]
    if data:
        config.append(f"data-raw = {_curl_quote(data)}")
    try:
        return subprocess.run(
            [
                "curl",
                "-s",
                "--max-time",
                str(CURL_MAX_TIME),
                "-X",
                method,
                "--config",
                "-",
                url,
            ],
            input="".join(line + "\n" for line in config),
            capture_output=True,
            text=True,
            timeout=CURL_MAX_TIME + _CURL_KILL_GRACE,
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(["curl"], 28, stdout="", stderr="")


def refresh_oauth_token() -> str:
    """Refresh the Twitch OAuth token via curl. Returns 'oauth:{token}' or empty string."""
    client_id = keychain_get("twitch_client_id")
    client_secret = keychain_get("twitch_client_secret")
    refresh_token = keychain_get("twitch_refresh_token")
    if not client_id or not client_secret or not refresh_token:
        return ""
    form = urlencode(
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
    )
    result = _curl(TOKEN_URL, "POST", data=form)
    try:
        data = json.loads(result.stdout)
        access_token = data["access_token"]
        new_refresh = data.get("refresh_token", refresh_token)
        keychain_set("twitch_oauth_token", f"oauth:{access_token}")
        keychain_set("twitch_refresh_token", new_refresh)
        return f"oauth:{access_token}"
    except Exception as e:
        print(f"Twitch: token refresh failed: {e}")
        return ""


def get_oauth_token() -> str:
    """Get the current OAuth token (oauth:xxx format), refreshing if needed."""
    token = keychain_get("twitch_oauth_token")
    if not token:
        token = refresh_oauth_token()
    return token


def get_bearer_token() -> str:
    """Get the bearer token (no oauth: prefix) for Helix API calls."""
    token = get_oauth_token()
    if token.startswith("oauth:"):
        return token[6:]
    return token


def get_client_id() -> str:
    """Read the Twitch client ID from keychain."""
    return keychain_get("twitch_client_id")


def http_request(
    url: str, headers: dict = None, method: str = "GET", data: str = None
) -> dict:
    """Make an HTTP request via curl subprocess and return parsed JSON."""
    result = _curl(url, method, headers=headers, data=data)
    if result.returncode == 28:
        print(f"Twitch: http_request timed out after {CURL_MAX_TIME} s for {url}")
        return {}
    try:
        return json.loads(result.stdout)
    except Exception as e:
        print(f"Twitch: http_request parse error for {url}: {e}")
        return {}
