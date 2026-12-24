"""Upload kept parrot clips to the trainer's inbox (POST /inbox), off the audio path.

No Talon imports. One daemon thread owns all network IO; the audio callback never calls in here.
Clips that fail to send stay on disk, subject to the pruning caps (see ClipStore.prune: samples go
first, named clips last), and go out on a later pass, oldest first, before anything newer.

What goes: "parrot missed" clips, near-misses, clips where a command pattern fired, "parrot teach
new" and "parrot practice" batches, a sample of ordinary automatic clips (the trainer's everyday
negatives), and any clip flagged with "parrot wrong".
Records without audio (fired clips past the daily audio allowance, discarded practice batches) wait
in the store's outbox until the trainer's GET /health answers `"sidecar_only": true`: a trainer
without that answers 400, which would mark them refused for good.
A flagged clip always goes under "<id>-wrong", whenever it was flagged, so it is its own upload
beside any plain upload of it (the trainer keeps the first upload of an id as it was).
"""

import base64
import json
import logging
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Optional

log = logging.getLogger("parrot_clips")

PRIVATE_FIELDS = (
    "upload",
    "sent_at",
    "sent_wrong_at",
    "rejected_plain",
    "rejected_wrong",
    "source_wav",
    "segment_wav",
)
RETRY_S = (30, 120, 300)  # waits after consecutive failures; the last repeats
IDLE_S = 60
HEALTH_RECHECK_S = 600  # after a trainer says it takes no records without audio
FINAL_STATUSES = (
    400,
    413,
)  # the only answers that say this clip itself cannot be taken


def http_post(url: str, body: bytes, token: str, timeout: float = 15.0) -> int:
    """POST JSON; returns the status. Raises OSError (URLError included) when unreachable."""
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status
    except urllib.error.HTTPError as err:
        return err.code


def http_get_health(url: str, token: str, timeout: float = 15.0) -> tuple:
    """GET the trainer's health; returns (status, JSON object or {}). Raises OSError when unreachable."""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status, raw = resp.status, resp.read()
    except urllib.error.HTTPError as err:
        return err.code, {}
    try:
        data = json.loads(raw)
    except ValueError:
        data = {}
    return status, data if isinstance(data, dict) else {}


DEFAULT_TOKEN_FILE = "~/.config/parrot-trainer/token"


def read_token(token_file: str) -> str:
    """The bearer token, or "" when none is kept. Never logged."""
    if not token_file:
        return ""
    try:
        return Path(token_file).expanduser().read_text().strip()
    except OSError:
        return ""


class ClipSender:
    def __init__(
        self,
        store,
        base_url: str,
        token_file: str = "",
        post: Callable[[str, bytes, str], int] = http_post,
        get: Callable[[str, str], tuple] = http_get_health,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.store = store  # ClipService swaps this when its settings are re-applied
        self.url = base_url.strip()
        self.token_file = token_file
        self._post = post
        self._get = get
        self._clock = clock
        self._no_sidecar_only_until = 0.0
        self._pending: deque = deque()
        self._queued: set = set()
        self._scanned = False
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.failures = 0

    @property
    def endpoint(self) -> str:
        return self.url.rstrip("/") + "/inbox"

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._loop, name="parrot-clips-send", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def wake(self) -> None:
        self._wake.set()

    def enqueue(self, ident: str) -> None:
        with self._lock:
            if ident not in self._queued:
                self._queued.add(ident)
                self._pending.append(ident)
        self._wake.set()

    def _scan_backlog(self) -> None:
        """Clips left unsent by an earlier run, oldest first, ahead of anything newer."""
        meta_dir = self.store.root / "_meta"
        found = []
        for mp in meta_dir.glob("*.json") if meta_dir.is_dir() else []:
            try:
                meta = json.loads(mp.read_text())
            except (OSError, ValueError):
                continue
            if self._jobs(meta):
                found.append(meta["id"])
        found.sort()  # ids start with their timestamp
        with self._lock:
            old = list(self._pending)
            self._pending.clear()
            self._queued.clear()
            for ident in found + old:
                if ident not in self._queued:
                    self._queued.add(ident)
                    self._pending.append(ident)

    @staticmethod
    def _jobs(meta: dict) -> list:
        """What is still to send with audio for this sidecar: "plain" and/or "wrong"."""
        out = []
        if meta.get("discarded"):
            return out
        if (
            meta.get("upload")
            and not meta.get("sidecar_only")  # goes from the outbox
            and not meta.get("sent_at")
            and not meta.get("rejected_plain")
        ):
            out.append("plain")
        if (
            meta.get("false_fire")
            and not meta.get("sent_wrong_at")
            and not meta.get("rejected_wrong")
        ):
            out.append("wrong")
        return out

    def run_once(self) -> bool:
        """Send everything pending. False when the trainer could not be reached (clips stay)."""
        if not self._scanned:
            self._scan_backlog()
            self._scanned = True
        while True:
            with self._lock:
                if not self._pending:
                    break
                ident = self._pending[0]
            ok = self._send_clip(ident)
            if not ok:
                return False
            with self._lock:
                self._pending.popleft()
                self._queued.discard(ident)
        return self._send_held()

    def _send_held(self) -> bool:
        """Send the records that carry no audio, once the trainer says it takes them."""
        outbox = self.store.root / "_outbox"
        if self._clock() < self._no_sidecar_only_until:
            return True
        # ids start with their timestamp; "practice-...-discard" sorts after every clip id
        held = sorted(outbox.glob("*.json")) if outbox.is_dir() else []
        if not held:
            return True
        token = read_token(self.token_file)
        try:
            status, health = self._get(self.url.rstrip("/") + "/health", token)
        except Exception as err:
            log.warning("parrot_clips: trainer unreachable (%s)", type(err).__name__)
            return False
        if status != 200:
            log.warning("parrot_clips: trainer health answered %s", status)
            return False
        if health.get("sidecar_only") is not True:
            self._no_sidecar_only_until = self._clock() + HEALTH_RECHECK_S
            return True
        for path in held:
            if self._stop.is_set():
                break
            if not self._send_record(path, token):
                return False
        return True

    def _send_record(self, path: Path, token: str) -> bool:
        ident = path.stem
        try:
            record = json.loads(path.read_text())
        except (OSError, ValueError):
            return True
        try:  # the clip's sidecar may have gained marks since; it is gone once pruned
            meta = self.store.root / "_meta" / f"{ident}.json"
            record = json.loads(meta.read_text())
        except (OSError, ValueError):
            pass
        sidecar = {
            k: v
            for k, v in record.items()
            if k not in PRIVATE_FIELDS and k != "false_fire"
        }
        status = self._deliver({"sidecar": sidecar}, token)
        if status is None:
            return False
        if status in (200, 202):
            self.store.update_meta(ident, sent_at=round(time.time(), 3))
        elif status in FINAL_STATUSES:
            log.warning("parrot_clips: trainer refused %s with %s", ident, status)
            self.store.update_meta(ident, rejected_plain=status)
        else:
            log.warning("parrot_clips: trainer answered %s", status)
            return False
        path.unlink(missing_ok=True)
        return True

    def _deliver(self, document: dict, token: str) -> Optional[int]:
        try:
            return self._post(self.endpoint, json.dumps(document).encode(), token)
        except Exception as err:
            log.warning("parrot_clips: trainer unreachable (%s)", type(err).__name__)
            return None

    def _send_clip(self, ident: str) -> bool:
        root = self.store.root
        try:
            meta = json.loads((root / "_meta" / f"{ident}.json").read_text())
        except (OSError, ValueError):
            return True  # pruned or unreadable: nothing to send
        try:
            window = (root / meta["source_wav"]).read_bytes()
        except (OSError, KeyError):
            return True
        token = read_token(self.token_file)
        for job in self._jobs(meta):
            sidecar = {k: v for k, v in meta.items() if k not in PRIVATE_FIELDS}
            if job == "wrong":
                sidecar["id"] = f"{ident}-wrong"
                sidecar["false_fire"] = meta["false_fire"]
                sidecar.pop("sidecar_only", None)  # this upload carries the audio
            else:
                sidecar.pop("false_fire", None)
            status = self._deliver(
                {"sidecar": sidecar, "window_wav": base64.b64encode(window).decode()},
                token,
            )
            if status is None:
                return False
            if status in (200, 202):
                self.store.update_meta(
                    ident,
                    **{
                        "sent_wrong_at" if job == "wrong" else "sent_at": round(
                            time.time(), 3
                        )
                    },
                )
            elif status in FINAL_STATUSES:
                # This one upload is refused for good (bad sidecar, too big); the other upload of
                # the clip and every other clip still go.
                log.warning("parrot_clips: trainer refused %s with %s", ident, status)
                self.store.update_meta(ident, **{f"rejected_{job}": status})
            else:
                # 401, 403, 404 and 5xx are about the setup or the trainer, not the clip: keep
                # everything and try again later.
                log.warning("parrot_clips: trainer answered %s", status)
                return False
        return True

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                ok = self.run_once()
            except Exception:
                log.exception("parrot_clips: send pass failed")
                ok = False
            if ok:
                self.failures = 0
            else:
                wait = RETRY_S[min(self.failures, len(RETRY_S) - 1)]
                self.failures += 1
            if ok:
                self._wake.wait(IDLE_S)
                self._wake.clear()
            else:
                self._stop.wait(wait)  # a new clip does not shorten the backoff
