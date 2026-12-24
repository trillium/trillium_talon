"""Keeps the forwarder child (`forward.py`) running, driven by a cron tick. No Talon imports.

Same shape as `herdr_links/links_scan.py`'s ScanRunner: `tick()` only polls and starts, so nothing here
waits on the child or the network, and no Python thread is started.
"""

import contextlib
import subprocess
import time
from pathlib import Path

from ..herdr_links.links_scan import find_tool, scan_env

SCRIPT = Path(__file__).resolve().with_name("forward.py")
FIRST_BACKOFF = 10.0
MAX_BACKOFF = 300.0
HEALTHY_AFTER = 60.0  # a child that ran this long was not crash-looping


def child_argv(python, directory, url, token_file, interval):
    return [
        python,
        str(SCRIPT),
        "--dir",
        str(directory),
        "--url",
        url,
        "--token-file",
        str(token_file),
        "--interval",
        str(interval),
    ]


class ForwardRunner:
    def __init__(self, argv_fn, log_path, popen=subprocess.Popen, clock=time.monotonic):
        self._argv_fn = argv_fn  # () -> argv, read at each start; a running child keeps its settings until it ends
        self._log_path = Path(log_path)
        self._popen = popen
        self._clock = clock
        self.proc = None
        self._started = 0.0
        self._next_start = 0.0
        self._backoff = FIRST_BACKOFF

    @property
    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def _start(self):
        self._log_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(self._log_path, "w") as log:
            self.proc = self._popen(
                self._argv_fn(),
                stdout=log,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                env=scan_env(),
            )
        self._started = self._clock()

    def tick(self):
        """Start the child if it is not running and its back-off is over. Never raises."""
        try:
            if self.running:
                return
            now = self._clock()
            if self.proc is not None:
                if now - self._started >= HEALTHY_AFTER:
                    self._backoff = FIRST_BACKOFF
                self._next_start = now + self._backoff
                self._backoff = min(MAX_BACKOFF, self._backoff * 2)
                self.proc = None
            if now >= self._next_start:
                self._start()
        except Exception as ex:
            print(f"[voice_forward] could not start the forwarder: {type(ex).__name__}")
            self._next_start = self._clock() + MAX_BACKOFF

    def stop(self):
        proc, self.proc = self.proc, None
        if proc is not None:
            with contextlib.suppress(Exception):
                proc.terminate()
                proc.wait(timeout=2)


def python_path():
    return find_tool("python3", scan_env())
