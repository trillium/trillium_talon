"""Follow the trainer's installed parrot model. Stdlib only, so it runs and is tested outside Talon.

Contract with the trainer (parrot-trainer):
    GET <url>/models/installed -> {"id": "<12 hex>", "sha256": "<64 hex, of model.pkl>", "labels": [...]}
    GET <url>/models/<id>/model.pkl -> the file's bytes
Both carry "Authorization: Bearer <token>" when a token is given: a trainer started with --token answers 401 without it.

Files in the parrot folder:
    model.pkl           the model Talon loads
    model.previous.pkl  the one before the last swap (what `parrot model back` restores)
    model.json          {id, sha256, since, previous: {id, sha256, since}}; written atomically, never by hand
    model.next.pkl      a verified download waiting for the main thread to swap it in

patterns.json is only ever read here. The label check runs on this Mac's own patterns.json and .talon files, because the
trainer's check ran against the trainer's copy of them.
"""

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

ID_RE = re.compile(r"^[0-9a-f]{12}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
TRIGGER_RE = re.compile(r"^\s*parrot\(([^)]+)\)\s*:", re.MULTILINE)
MAX_MODEL_BYTES = 512 * 1024 * 1024
CHUNK = 1 << 20

MODEL = "model.pkl"
PREVIOUS = "model.previous.pkl"
NEXT = "model.next.pkl"
STATE = "model.json"


class UpdateError(RuntimeError):
    """Something went wrong that the person should hear about once."""


class Unreachable(Exception):
    """The trainer did not answer, or answered nothing usable yet. Never reported; nothing changes."""


@dataclass
class Installed:
    id: str
    sha256: str
    labels: list = field(default_factory=list)


def _atomic_write(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


def label_problems(labels, patterns_path: Path, talon_roots=()) -> list:
    """What the candidate's classes break on this Mac. Reads patterns.json and .talon files; writes nothing.

    Only breakage the new classes cause is reported: a pattern whose sounds are not all in `labels`, said with the
    parrot(...) lines in .talon files that depend on it. A parrot(name) with no pattern of that name was already broken.
    """
    if not Path(patterns_path).is_file():
        return []
    try:
        patterns = json.loads(Path(patterns_path).read_text(encoding="utf-8"))
        wanted = {
            n: list(p.get("sounds", []))
            for n, p in patterns.items()
            if isinstance(p, dict)
        }
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        raise UpdateError(
            f"patterns.json cannot be read ({exc}); keeping the current model"
        ) from exc
    have = set(labels)
    used = {}
    for root in talon_roots:
        for path in Path(root).rglob("*.talon"):
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            for name in TRIGGER_RE.findall(text):
                used.setdefault(name.strip(), set()).add(path.name)
    problems = []
    for name, sounds in sorted(wanted.items()):
        missing = [s for s in sounds if s not in have]
        if missing:
            where = (
                f" (used by {', '.join(sorted(used[name]))})" if name in used else ""
            )
            problems.append(f"pattern {name!r} needs {', '.join(missing)}{where}")
    return problems


class Updater:
    def __init__(
        self,
        home,
        url,
        patterns_path=None,
        talon_roots=(),
        clock=time.time,
        timeout=10.0,
        token="",
    ):
        self.home = Path(home)
        self.url = url.rstrip("/")
        self.token = token
        self.patterns_path = (
            Path(patterns_path) if patterns_path else self.home / "patterns.json"
        )
        self.talon_roots = tuple(talon_roots)
        self.clock = clock
        self.timeout = timeout

    @property
    def model_path(self) -> Path:
        return self.home / MODEL

    def state(self) -> dict:
        try:
            data = json.loads((self.home / STATE).read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_state(self, state: dict) -> None:
        _atomic_write(
            self.home / STATE, json.dumps(state, indent=1, sort_keys=True).encode()
        )

    def _open(self, path: str):
        try:
            req = urllib.request.Request(f"{self.url}{path}")
            if self.token:
                req.add_header("Authorization", f"Bearer {self.token}")
            return urllib.request.urlopen(req, timeout=self.timeout)
        except urllib.error.HTTPError as exc:
            raise Unreachable(f"{path}: HTTP {exc.code}") from exc
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise Unreachable(f"{path}: {exc}") from exc

    def installed(self) -> Installed:
        try:
            with self._open("/models/installed") as resp:
                body = json.loads(resp.read(1 << 20))
        except (OSError, ValueError) as exc:
            raise Unreachable(f"/models/installed: {exc}") from exc
        if (
            not isinstance(body, dict)
            or not ID_RE.match(str(body.get("id", "")))
            or not SHA_RE.match(str(body.get("sha256", "")))
        ):
            raise Unreachable(
                "/models/installed answered without a usable id and sha256"
            )
        labels = body.get("labels")
        return Installed(
            body["id"], body["sha256"], list(labels) if isinstance(labels, list) else []
        )

    def loaded_id(self) -> Optional[str]:
        return self.state().get("id")

    def adopt_if_same(self, inst: Installed) -> bool:
        """model.pkl already holds the installed bytes (from before the trainer delivered models, copied into this
        folder by hand or by an older trainer's install, or put back by a checkout): record that in model.json and download nothing.
        The bytes are hashed every time; model.json's id says what was once loaded, not what the file holds now.
        """
        if not self.model_path.is_file() or file_sha256(self.model_path) != inst.sha256:
            return False
        state = self.state()
        if state.get("id") != inst.id or state.get("sha256") != inst.sha256:
            self._save_state(
                {
                    **state,
                    "id": inst.id,
                    "sha256": inst.sha256,
                    "since": (
                        self.clock()
                        if state.get("sha256")
                        else state.get("since") or self.model_path.stat().st_mtime
                    ),
                }
            )
        return True

    def decline_current(self) -> None:
        """Remember that the bytes in model.pkl are not to be followed again (they would not load)."""
        state = self.state()
        sha = file_sha256(self.model_path)
        self._save_state(
            {
                **state,
                "declined": state.get("id") if state.get("sha256") == sha else None,
                "declined_sha256": sha,
            }
        )

    def download(self, inst: Installed) -> Path:
        """Fetch model.pkl for `inst` to model.next.pkl; it exists only once its sha256 matched."""
        part = self.home / (NEXT + ".part")
        h = hashlib.sha256()
        size = 0
        try:
            with (
                self._open(f"/models/{inst.id}/model.pkl") as resp,
                open(part, "wb") as out,
            ):
                length = int(resp.headers.get("Content-Length") or -1)
                if length > MAX_MODEL_BYTES:
                    raise UpdateError(
                        f"model {inst.id} claims {length} bytes; keeping the current model"
                    )
                while chunk := resp.read(CHUNK):
                    size += len(chunk)
                    if size > MAX_MODEL_BYTES:
                        raise UpdateError(
                            f"model {inst.id} is larger than {MAX_MODEL_BYTES} bytes; keeping the current model"
                        )
                    h.update(chunk)
                    out.write(chunk)
                out.flush()
                os.fsync(out.fileno())
            if length >= 0 and size != length:
                raise Unreachable(f"model {inst.id}: got {size} of {length} bytes")
        except (OSError, ValueError) as exc:
            part.unlink(missing_ok=True)
            raise Unreachable(f"model {inst.id}: {exc}") from exc
        except (UpdateError, Unreachable):
            part.unlink(missing_ok=True)
            raise
        if h.hexdigest() != inst.sha256:
            part.unlink(missing_ok=True)
            raise UpdateError(
                f"model {inst.id} downloaded with the wrong sha256; keeping the current model"
            )
        nxt = self.home / NEXT
        os.replace(part, nxt)
        return nxt

    def check_labels(self, inst: Installed) -> None:
        if not inst.labels:
            raise UpdateError(
                f"model {inst.id} came without its class names, so patterns.json cannot be checked; keeping the current model"
            )
        problems = label_problems(inst.labels, self.patterns_path, self.talon_roots)
        if problems:
            raise UpdateError(
                f"model {inst.id} does not fit this Mac's patterns: "
                + "; ".join(problems)
                + ". Keeping the current model."
            )

    def fetch_candidate(self, inst: Installed) -> Optional[Path]:
        """Download and verify the installed model if it is not the loaded one. None when there is nothing to swap."""
        if self.adopt_if_same(inst):
            (self.home / NEXT).unlink(missing_ok=True)
            return None
        self.check_labels(inst)
        return self.download(inst)

    def swap_in(self, inst: Installed) -> None:
        """Make model.next.pkl the model. Keeps the old file as model.previous.pkl. Run on the thread that then reloads."""
        nxt = self.home / NEXT
        if not nxt.is_file() or file_sha256(nxt) != inst.sha256:
            raise UpdateError(
                f"model {inst.id} is no longer the verified download; keeping the current model"
            )
        state = self.state()
        if self.model_path.is_file():
            prev = self._entry(self.model_path, state)
            os.replace(self.model_path, self.home / PREVIOUS)
        else:
            prev = None
        os.replace(nxt, self.model_path)
        new = {"id": inst.id, "sha256": inst.sha256, "since": self.clock()}
        if prev:
            new["previous"] = prev
        self._save_state(new)

    def back(self) -> dict:
        """Swap model.previous.pkl and model.pkl. Raises UpdateError with nothing changed when there is no previous."""
        prev = self.home / PREVIOUS
        if not prev.is_file():
            raise UpdateError("there is no previous model to go back to")
        state = self.state()
        leaving = self._entry(self.model_path, state)
        restored = self._entry(prev, state.get("previous") or {})
        tmp = self.home / "model.swap.pkl"
        os.replace(self.model_path, tmp)
        os.replace(prev, self.model_path)
        os.replace(tmp, prev)
        new = {
            **restored,
            "since": self.clock(),
            "previous": leaving,
            "declined": leaving.get("id"),
            "declined_sha256": leaving["sha256"],
        }
        self._save_state(new)
        return new

    @staticmethod
    def _entry(path: Path, recorded: dict) -> dict:
        """{id, sha256, since} for the file as it is now. model.json is only believed about the id and since when the
        bytes still hash to what it recorded: the trainer or a person may have written the file directly.
        """
        sha = file_sha256(path)
        entry = {"sha256": sha}
        if recorded.get("sha256") == sha:
            entry.update({k: recorded[k] for k in ("id", "since") if k in recorded})
        return entry

    def declined(self, inst: Installed) -> bool:
        """The person went back from this installed model; leave it alone until the trainer installs another."""
        state = self.state()
        return (
            state.get("declined") == inst.id
            or state.get("declined_sha256") == inst.sha256
        )


def describe(state: dict) -> str:
    if not state.get("id") and not state.get("sha256"):
        return (
            "Parrot model: not recorded yet, loaded from the file in the parrot folder"
        )
    when = (
        time.strftime("%Y-%m-%d %H:%M", time.localtime(state["since"]))
        if state.get("since") is not None
        else "an unknown time"
    )
    return (
        f"Parrot model {state.get('id') or state['sha256'][:12]}, loaded since {when}"
    )
