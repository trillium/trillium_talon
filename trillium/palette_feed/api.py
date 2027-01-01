"""Request routing for the palette feed. Talon is reached only through `Backend`."""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, BinaryIO, Protocol
from urllib.parse import parse_qs, urlsplit

from .auth import is_authorized
from .denylist import denied_by
from .dispatch import DispatchTimeout
from .limits import BodyError, RateLimiter, parse_content_length, read_body
from .page import CONTENT_TYPE as PAGE_CONTENT_TYPE
from .page import (
    ICON_PATH,
    MANIFEST_CONTENT_TYPE,
    MANIFEST_PATH,
    html_page,
    icon_png,
    manifest,
)
from .remote import RepeaterDenied, RepeaterFailed, RepeaterUnavailable
from .serialize import referenced_lists
from .simparse import NoMatch, normalize_rule, parse_sim

MAX_PHRASE_LEN = 200
MAX_ID_LEN = 64
ENGINE_INACTIVE_HINT = (
    "Talon's speech engine is not running on this machine, so it cannot run commands "
    + "from here. Start or attach the speech engine in Talon (check the Talon menu, "
    + "Speech Recognition), then tap again. Searching the command list still works."
)
REPEATER_UNAVAILABLE_HINT = (
    "This Mac's Talon has no repeater loaded (user.repeater_status is missing), so "
    + "Repeat last and Reverse cannot run. The other buttons still work."
)
REPEATER_ACTIONS = ("repeat", "reverse")
_LIST_NAME = re.compile(r"^[A-Za-z0-9_.]{1,100}$")


class Backend(Protocol):
    def state(self) -> dict[str, Any]: ...
    def commands(self) -> dict[str, Any]: ...
    def list_entries(self, name: str) -> list[str]: ...
    def modes(self) -> set[str]: ...
    def sim(self, phrase: str) -> str:
        """Raw `_sim` text; raises NoMatch when the phrase does not parse."""
        ...

    def engine_active(self) -> bool:
        """True when a speech engine is attached, so `execute` can actually dispatch."""
        ...

    def execute(self, phrase: str) -> None:
        """Run the phrase like speech; raises DispatchTimeout if it never ran."""
        ...

    def remote(self) -> dict[str, Any]:
        """The remote view's buttons for the app in front (see remote.py)."""
        ...

    def repeater(self, do: str) -> str:
        """Run the repeater's `repeat` or `reverse`; returns what it acted on.

        Raises RepeaterDenied, RepeaterFailed, RepeaterUnavailable or DispatchTimeout.
        """
        ...


@dataclass(frozen=True)
class Config:
    max_body_bytes: int = 4096
    require_command_mode: bool = True
    # Read endpoints answer without a token. Gated routes need one; with no token
    # configured at all they answer 401 (fail closed) rather than running anything.
    open_reads: bool = False
    # `/execute` answers without a token too. Opt-in per host, for a bind whose network
    # is the boundary: while this is on, any device that can reach the bind can run
    # Talon commands. A valid token is still accepted; it is simply not required.
    open_execute: bool = False
    # The host the server binds. A browser request carrying an `Origin` header is only
    # served when that origin's host is this one (or the host the request was sent to),
    # so a page on another site cannot drive `/execute` through the visitor's browser.
    bind_host: str | None = None


# GETs that `open_reads` publishes to any tailnet caller. `/` is the static phone page:
# it carries no secrets, and without it there is nothing for the phone to load. The
# manifest and icon are what a phone reads to add that page to its home screen.
_READ_PATHS = ("/", "/state", "/commands", "/remote", MANIFEST_PATH, ICON_PATH)
# POSTs that run something on the Mac, all opened together by `open_execute`.
_EXECUTE_PATHS = ("/execute", "/repeater")


def _is_read(method: str, path: str) -> bool:
    return method == "GET" and (path in _READ_PATHS or path.startswith("/lists/"))


def _is_execute(method: str, path: str) -> bool:
    return method == "POST" and path in _EXECUTE_PATHS


@dataclass
class Response:
    status: int
    body: dict[str, Any] | None = None
    headers: dict[str, str] = field(default_factory=dict)
    # `raw` is the exact response body; when it is set, `body` is ignored. It is how
    # the HTML page is served without going through the JSON encoder.
    content_type: str = "application/json"
    raw: bytes | None = None


def _origin_host(origin: str) -> str | None:
    try:
        return (urlsplit(origin).hostname or None) if origin != "null" else None
    except ValueError:
        return None


def _is_json(content_type: str | None) -> bool:
    media = (content_type or "").split(";", 1)[0].strip().lower()
    return media == "application/json"


def _error(status: int, code: str, **extra: Any) -> Response:
    return Response(status, {"ok": False, "error": code, **extra})


class PaletteApi:
    def __init__(
        self,
        token: str | None,
        backend: Backend,
        limiter: RateLimiter,
        config: Config = Config(),
    ):
        self._token = token
        self._backend = backend
        self._limiter = limiter
        self._config = config

    def _permitted(self, method: str, path: str, headers: Mapping[str, str]) -> bool:
        """Open reads, then an open `/execute`, then the token.

        An absent token can never authorize a gated route: it only stays out of the way
        when that route was explicitly opened.
        """
        if self._config.open_reads and _is_read(method, path):
            return True
        if self._config.open_execute and _is_execute(method, path):
            return True
        if self._token is None:
            return False
        return is_authorized(headers.get("authorization"), self._token)

    def handle(
        self,
        method: str,
        target: str,
        headers: Mapping[str, str],
        rfile: BinaryIO | None = None,
    ) -> Response:
        headers = {k.lower(): v for k, v in headers.items()}
        url = urlsplit(target)
        if not self._permitted(method, url.path, headers):
            return Response(
                401,
                {"ok": False, "error": "unauthorized"},
                {"WWW-Authenticate": "Bearer"},
            )
        query = {k: v[-1] for k, v in parse_qs(url.query).items()}
        path = url.path
        if method == "GET":
            if path == "/":
                return Response(200, content_type=PAGE_CONTENT_TYPE, raw=html_page())
            if path == "/state":
                return Response(200, self._backend.state())
            if path == "/commands":
                return self._commands(query, headers)
            if path == "/remote":
                return self._remote(query)
            if path == MANIFEST_PATH:
                return Response(200, content_type=MANIFEST_CONTENT_TYPE, raw=manifest())
            if path == ICON_PATH:
                icon = icon_png()
                if not icon:
                    return _error(404, "not_found")
                return Response(200, content_type="image/png", raw=icon)
            if path.startswith("/lists/"):
                return self._list(path[len("/lists/") :])
        elif method == "POST" and path == "/execute":
            return self._execute(query, headers, rfile)
        elif method == "POST" and path == "/repeater":
            return self._repeater(query, headers, rfile)
        return _error(404, "not_found")

    def _origin_allowed(self, origin: str, headers: Mapping[str, str]) -> bool:
        host = _origin_host(origin)
        if host is None:
            return False
        allowed = {self._config.bind_host} if self._config.bind_host else set()
        if self._config.bind_host in (None, "127.0.0.1", "::1", "localhost"):
            allowed |= {"127.0.0.1", "::1", "localhost"}
        # Same-origin: the page was loaded from the address the phone typed (a tailnet
        # name or a `tailscale serve` hostname), which is the Host it sends back here.
        try:
            sent_to = urlsplit("//" + headers.get("host", "")).hostname
        except ValueError:
            sent_to = None
        if sent_to:
            allowed.add(sent_to)
        return host.lower() in {a.lower() for a in allowed if a}

    def _commands(self, query: dict[str, str], headers: dict[str, str]) -> Response:
        payload = self._backend.commands()
        rev = payload["commands_rev"]
        etag = f'"{rev}"'
        if query.get("rev") == rev or headers.get("if-none-match") == etag:
            return Response(304, None, {"ETag": etag})
        needle = query.get("q", "").lower()
        if needle:
            kept = [c for c in payload["commands"] if needle in c["rule"].lower()]
            return Response(200, {**payload, "count": len(kept), "commands": kept})
        return Response(200, payload, {"ETag": etag})

    def _remote(self, query: dict[str, str]) -> Response:
        payload = self._backend.remote()
        if query.get("rev") == payload["rev"]:
            return Response(304, None)
        return Response(200, payload)

    def _list(self, name: str) -> Response:
        allowed = referenced_lists(self._backend.commands()["commands"])
        if not _LIST_NAME.match(name) or name not in allowed:
            return _error(404, "unknown_list")
        return Response(
            200, {"name": name, "entries": self._backend.list_entries(name)}
        )

    def _read_post(
        self, headers: dict[str, str], rfile: BinaryIO | None
    ) -> bytes | Response:
        """The checks every running POST shares, in order; the body, or the refusal."""
        origin = headers.get("origin")
        if origin is not None and not self._origin_allowed(origin, headers):
            return _error(403, "origin_not_allowed")
        # text/plain and form types are CORS "simple requests" that a browser sends
        # cross-site without a preflight; JSON is not, so requiring it closes that door.
        if not _is_json(headers.get("content-type")):
            return _error(415, "unsupported_media_type")
        allowed, retry_after = self._limiter.check()
        if not allowed:
            return Response(
                429,
                {"ok": False, "error": "rate_limited"},
                {"Retry-After": str(max(1, int(retry_after + 0.999)))},
            )
        if "transfer-encoding" in headers:
            return _error(411, "length_required")
        try:
            length = parse_content_length(
                headers.get("content-length"), self._config.max_body_bytes
            )
            return read_body(rfile, length) if rfile is not None else b""
        except BodyError as exc:
            return _error(exc.status, exc.code)

    def _not_in_command_mode(self, query: dict[str, str]) -> bool:
        return (
            self._config.require_command_mode
            and query.get("force") != "1"
            and "command" not in self._backend.modes()
        )

    def _execute(
        self, query: dict[str, str], headers: dict[str, str], rfile: BinaryIO | None
    ) -> Response:
        raw = self._read_post(headers, rfile)
        if isinstance(raw, Response):
            return raw
        request = _parse_execute_body(raw)
        if isinstance(request, Response):
            return request
        phrase, command_id = request

        blocked = denied_by(phrase)
        if blocked:
            return _error(403, "denied")
        if self._not_in_command_mode(query):
            return _error(423, "not_in_command_mode")

        try:
            matches = parse_sim(self._backend.sim(phrase))
        except NoMatch:
            return _error(422, "no_match")
        if len(matches) != 1:
            return _error(422, "not_single_command", count=len(matches))
        match = matches[0]
        if denied_by(match.rule):
            return _error(403, "denied")
        if command_id is not None:
            command = next(
                (
                    c
                    for c in self._backend.commands()["commands"]
                    if c["id"] == command_id
                ),
                None,
            )
            if command is None:
                return _error(404, "unknown_command")
            if normalize_rule(command["rule"]) != normalize_rule(match.rule):
                return _error(
                    409,
                    "rule_mismatch",
                    would_run={"rule": match.rule, "path": match.path},
                )
        result = {"matched_rule": match.rule, "path": match.path}
        if query.get("dry_run") == "1":
            return Response(200, {"ok": True, "dry_run": True, **result})
        # `dry_run` above only parses (`_sim` needs no engine), so it stays available on a
        # catalogue-only device. A real run with no engine would be a silent no-op, so
        # refuse it loudly before anything is dispatched.
        if not self._backend.engine_active():
            return _error(503, "engine_inactive", hint=ENGINE_INACTIVE_HINT)
        try:
            self._backend.execute(phrase)
        except DispatchTimeout:
            # The job is cancelled if Talon had not started it, but one already running
            # cannot be stopped, so the caller is told it may still run.
            return _error(504, "execute_timeout", may_still_run=True)
        return Response(200, {"ok": True, **result})

    def _repeater(
        self, query: dict[str, str], headers: dict[str, str], rfile: BinaryIO | None
    ) -> Response:
        raw = self._read_post(headers, rfile)
        if isinstance(raw, Response):
            return raw
        do = _parse_repeater_body(raw)
        if isinstance(do, Response):
            return do
        if self._not_in_command_mode(query):
            return _error(423, "not_in_command_mode")
        try:
            label = self._backend.repeater(do)
        except RepeaterDenied:
            return _error(403, "denied")
        except RepeaterFailed as exc:
            return _error(500, "repeater_failed", did=do, label=str(exc))
        except RepeaterUnavailable:
            return _error(503, "repeater_unavailable", hint=REPEATER_UNAVAILABLE_HINT)
        except DispatchTimeout:
            return _error(504, "execute_timeout", may_still_run=True)
        return Response(200, {"ok": True, "did": do, "label": label})


def _parse_repeater_body(raw: bytes) -> str | Response:
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return _error(400, "invalid_json")
    if not isinstance(data, dict) or data.get("do") not in REPEATER_ACTIONS:
        return _error(400, "invalid_repeater_action")
    return data["do"]


def _parse_execute_body(raw: bytes) -> tuple[str, str | None] | Response:
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return _error(400, "invalid_json")
    if not isinstance(data, dict):
        return _error(400, "invalid_json")
    phrase = data.get("phrase")
    command_id = data.get("id")
    if (
        not isinstance(phrase, str)
        or not phrase.strip()
        or len(phrase) > MAX_PHRASE_LEN
        or not phrase.isprintable()
    ):
        return _error(400, "invalid_phrase")
    if command_id is not None and (
        not isinstance(command_id, str) or len(command_id) > MAX_ID_LEN
    ):
        return _error(400, "invalid_id")
    return phrase.strip(), command_id
