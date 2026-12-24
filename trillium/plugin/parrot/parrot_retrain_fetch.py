"""One request to the parrot trainer, run by Talon as a child process so nothing inside Talon waits on the network.

    python3 -I parrot_retrain_fetch.py status|install <trainer url> <token file> <timeout seconds>

Prints {"code": <HTTP status, 0 when unanswered>, "body": <the JSON object answered, or {}>}. Stdlib only, and it must
run on the system's python3 (3.9 on macOS).
"""

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROUTES = {"status": ("GET", "/retrain/status"), "install": ("POST", "/models/install")}


def request(verb, url, token, timeout):
    method, path = ROUTES[verb]
    req = urllib.request.Request(url.rstrip("/") + path, method=method)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                code, raw = resp.status, resp.read()
        except urllib.error.HTTPError as err:
            code, raw = err.code, err.read()
    except (OSError, ValueError):
        return {"code": 0, "body": {}}
    try:
        body = json.loads(raw)
    except ValueError:
        body = {}
    return {"code": code, "body": body if isinstance(body, dict) else {}}


def main(argv):
    verb, url, token_file, timeout = argv
    # -I leaves this folder off sys.path
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from parrot_clips_send import read_token

    print(json.dumps(request(verb, url, read_token(token_file), float(timeout))))


if __name__ == "__main__":
    main(sys.argv[1:])
