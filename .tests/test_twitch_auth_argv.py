"""Twitch helper secrets stay off every child process's argv.

Any local user can read a process's arguments (ps). The helper used to pass
the Helix bearer token and Client-Id as curl -H arguments, the client secret
and refresh token as curl -d arguments, and each new token as security's -w
argument. These tests run the helper under a scratch HOME with a PATH whose
`curl` logs its argv and then runs the real curl against a local HTTP server,
and whose `security` is a stand-in that logs its argv and keeps items in a JSON
file. The real macOS keychain is never touched.

The stand-in's `-i` mode follows Apple's SecurityTool/macOS sources: readline()
in readline.c ends a line at '\\n' and drops a last line with none, and
split_line() in security.c honours '"' and "'" quotes with backslash escapes.
"""

import json
import os
import shutil
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

import pytest

from trillium.plugin.twitch import twitch_auth

# Same shapes as Twitch's real credentials (30-character client id, secret and
# access token, 50-character refresh token); none of them is a real credential.
CLIENT_ID = "gp762nuuoqcoxypju8c569th9wz7q5"
CLIENT_SECRET = "nyo51xcdrerl8z9m56w9w6wg5n9vfz"
ACCESS_TOKEN = "jostpf5q0uzmxmkba9iyug38kjtgh2"
REFRESH_TOKEN = "eyrlqxm1kq0xt7jfbopo6fxf5qmv3lbtz6tryq3ngm2drwfjqg"
NEW_ACCESS_TOKEN = "k8lwzx3q0bqv7e9m2rj4uyd6tc1hfa"
NEW_REFRESH_TOKEN = "r5gq2ylw9pjx0t4mzv8ckd3hn6ebsu1oa7fiw2qz5nxl3rtj4y"

REAL_CURL = shutil.which("curl")

CURL_SHIM = """
import json, os, sys
with open(os.environ["TWITCH_ARGV_LOG"], "a") as log:
    log.write(json.dumps({"prog": "curl", "argv": sys.argv[1:]}) + "\\n")
os.execv(%r, [%r] + sys.argv[1:])
"""

SECURITY_STAND_IN = r"""
import json, os, sys

STORE = os.path.join(os.environ["HOME"], "stand-in-keychain.json")
with open(os.environ["TWITCH_ARGV_LOG"], "a") as log:
    log.write(json.dumps({"prog": "security", "argv": sys.argv[1:]}) + "\n")


def load():
    try:
        with open(STORE) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def save(items):
    with open(STORE, "w") as f:
        json.dump(items, f)


def opts(args, takes_value):
    found, i = {}, 0
    while i < len(args):
        flag = args[i]
        if flag in takes_value:
            found[flag] = args[i + 1]
            i += 2
        else:
            found[flag] = True
            i += 1
    return found


def run(args):
    if not args:
        return 0
    cmd, rest = args[0], args[1:]
    items = load()
    if cmd == "find-generic-password":
        o = opts(rest, {"-s", "-a"})
        key = o["-s"] + "|" + o["-a"]
        if key not in items:
            return 44
        print(items[key])
        return 0
    if cmd == "delete-generic-password":
        o = opts(rest, {"-s", "-a"})
        if items.pop(o["-s"] + "|" + o["-a"], None) is None:
            return 44
        save(items)
        return 0
    if cmd == "add-generic-password":
        o = opts(rest, {"-s", "-a", "-w"})
        key = o["-s"] + "|" + o["-a"]
        if key in items and "-U" not in o:
            return 45
        items[key] = o["-w"]
        save(items)
        return 0
    return 2


SPACE = " \t\n\v\f\r"


def split_line(line):
    args, cur, state, quote = [], "", "ws", None
    for ch in line:
        if state == "ws":
            if ch in SPACE:
                continue
            if ch in "\"'":
                quote, state, cur = ch, "quoted", ""
                continue
            state, cur = "arg", ""
        if state == "arg":
            if ch == "\\":
                state = "arg_esc"
                continue
            elif ch in SPACE:
                args.append(cur)
                state = "ws"
            else:
                cur += ch
        if state == "quoted":
            if ch == "\\":
                state = "quoted_esc"
                continue
            if ch == quote:
                args.append(cur)
                state = "ws"
            else:
                cur += ch
        if state == "arg_esc":
            cur += ch
            state = "arg"
        if state == "quoted_esc":
            cur += ch
            state = "quoted"
    if state != "ws":
        args.append(cur)
    return args


if sys.argv[1:] == ["-i"]:
    result = 0
    for line in sys.stdin.read().split("\n")[:-1]:
        result = run(split_line(line))
    sys.exit(result)
sys.exit(run(sys.argv[1:]))
"""


def _launcher(path, script_path):
    """A /bin/sh wrapper, so a Python path with spaces needs no shebang."""
    path.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script_path}" "$@"\n')
    path.chmod(0o755)


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    """Scratch HOME, logging curl and stand-in security first on PATH."""
    if REAL_CURL is None:
        pytest.skip("curl is not installed")
    home = tmp_path / "home"
    home.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "curl_shim.py").write_text(CURL_SHIM % (REAL_CURL, REAL_CURL))
    (lib / "security_stand_in.py").write_text(SECURITY_STAND_IN)
    _launcher(bin_dir / "curl", lib / "curl_shim.py")
    _launcher(bin_dir / "security", lib / "security_stand_in.py")
    log = tmp_path / "argv.jsonl"
    log.touch()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("TWITCH_ARGV_LOG", str(log))
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    class Scratch:
        def argvs(self):
            return [json.loads(line) for line in log.read_text().splitlines()]

        def store(self):
            path = home / "stand-in-keychain.json"
            return json.loads(path.read_text()) if path.exists() else {}

        def put(self, service, value):
            items = self.store()
            items[f"{service}|talon_chat_assistant"] = value
            (home / "stand-in-keychain.json").write_text(json.dumps(items))

    return Scratch()


@pytest.fixture
def server():
    """Local HTTP server that records each request and answers JSON."""
    received = []
    replies = {}

    class Handler(BaseHTTPRequestHandler):
        def _handle(self):
            length = int(self.headers.get("Content-Length") or 0)
            received.append(
                {
                    "method": self.command,
                    "path": self.path,
                    "headers": dict(self.headers),
                    "body": self.rfile.read(length).decode("utf-8"),
                }
            )
            payload = json.dumps(replies.get(self.path.split("?")[0], {})).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = do_POST = do_PATCH = _handle

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    class Server:
        url = f"http://127.0.0.1:{httpd.server_address[1]}"
        requests = received
        reply = replies

    yield Server()
    httpd.shutdown()
    httpd.server_close()


def _argv_secrets(scratch, secrets):
    """Every (program, secret) pair where the secret shows in that program's argv."""
    return [
        (entry["prog"], secret)
        for entry in scratch.argvs()
        for secret in secrets
        if any(secret in arg for arg in entry["argv"])
    ]


def test_http_request_get_sends_bearer_and_client_id_off_argv(scratch, server):
    """twitch_helix._helix_get's call shape: bearer and Client-Id headers."""
    server.reply["/helix/users"] = {"data": [{"id": "141981764", "login": "twitchdev"}]}

    data = twitch_auth.http_request(
        f"{server.url}/helix/users?login=twitchdev",
        headers={"Authorization": f"Bearer {ACCESS_TOKEN}", "Client-Id": CLIENT_ID},
    )

    assert data == {"data": [{"id": "141981764", "login": "twitchdev"}]}
    [request] = server.requests
    assert request["method"] == "GET"
    assert request["path"] == "/helix/users?login=twitchdev"
    assert request["headers"]["Authorization"] == f"Bearer {ACCESS_TOKEN}"
    assert request["headers"]["Client-Id"] == CLIENT_ID
    assert [e["prog"] for e in scratch.argvs()] == ["curl"]
    assert _argv_secrets(scratch, [ACCESS_TOKEN, CLIENT_ID]) == []


def test_http_request_patch_sends_bearer_off_argv_and_body_intact(scratch, server):
    """twitch_helix._helix_patch's call shape: set_channel_title's JSON body."""
    body = json.dumps({"title": 'Voice coding "Talon" \\ día 3'})

    twitch_auth.http_request(
        f"{server.url}/helix/channels?broadcaster_id=141981764",
        headers={
            "Authorization": f"Bearer {ACCESS_TOKEN}",
            "Client-Id": CLIENT_ID,
            "Content-Type": "application/json",
        },
        method="PATCH",
        data=body,
    )

    [request] = server.requests
    assert request["method"] == "PATCH"
    assert request["headers"]["Authorization"] == f"Bearer {ACCESS_TOKEN}"
    assert request["headers"]["Content-Type"] == "application/json"
    assert request["body"] == body
    assert _argv_secrets(scratch, [ACCESS_TOKEN, CLIENT_ID]) == []


def test_refresh_oauth_token_keeps_every_secret_off_argv(scratch, server, monkeypatch):
    """The client secret and long-lived refresh token go to Twitch's token
    endpoint, and the new tokens go back to the keychain, all off argv."""
    scratch.put("twitch_client_id", CLIENT_ID)
    scratch.put("twitch_client_secret", CLIENT_SECRET)
    scratch.put("twitch_refresh_token", REFRESH_TOKEN)
    server.reply["/oauth2/token"] = {
        "access_token": NEW_ACCESS_TOKEN,
        "refresh_token": NEW_REFRESH_TOKEN,
        "expires_in": 14124,
        "scope": ["channel:manage:broadcast", "chat:read", "chat:edit"],
        "token_type": "bearer",
    }
    monkeypatch.setattr(twitch_auth, "TOKEN_URL", f"{server.url}/oauth2/token")

    assert twitch_auth.refresh_oauth_token() == f"oauth:{NEW_ACCESS_TOKEN}"

    [request] = server.requests
    assert request["method"] == "POST"
    assert request["path"] == "/oauth2/token"
    assert parse_qs(request["body"], strict_parsing=True) == {
        "client_id": [CLIENT_ID],
        "client_secret": [CLIENT_SECRET],
        "refresh_token": [REFRESH_TOKEN],
        "grant_type": ["refresh_token"],
    }
    assert scratch.store() == {
        "twitch_client_id|talon_chat_assistant": CLIENT_ID,
        "twitch_client_secret|talon_chat_assistant": CLIENT_SECRET,
        "twitch_refresh_token|talon_chat_assistant": NEW_REFRESH_TOKEN,
        "twitch_oauth_token|talon_chat_assistant": f"oauth:{NEW_ACCESS_TOKEN}",
    }
    progs = {e["prog"] for e in scratch.argvs()}
    assert progs == {"curl", "security"}
    secrets = [
        CLIENT_ID,
        CLIENT_SECRET,
        REFRESH_TOKEN,
        NEW_ACCESS_TOKEN,
        NEW_REFRESH_TOKEN,
    ]
    assert _argv_secrets(scratch, secrets) == []


def test_keychain_set_replaces_value_off_security_argv(scratch):
    scratch.put("twitch_oauth_token", f"oauth:{ACCESS_TOKEN}")

    twitch_auth.keychain_set("twitch_oauth_token", f"oauth:{NEW_ACCESS_TOKEN}")

    assert scratch.store() == {
        "twitch_oauth_token|talon_chat_assistant": f"oauth:{NEW_ACCESS_TOKEN}"
    }
    assert twitch_auth.keychain_get("twitch_oauth_token") == (
        f"oauth:{NEW_ACCESS_TOKEN}"
    )
    assert _argv_secrets(scratch, [ACCESS_TOKEN, NEW_ACCESS_TOKEN]) == []
