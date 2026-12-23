"""Screen + microphone recorder behind "record start" / "record stop".

Pure Python, no talon import. ffmpeg's avfoundation input records the main
display and one microphone. Talon is ffmpeg's parent, so macOS applies
Talon's own Screen Recording and Microphone permissions to it.

The capture is a fragmented MP4, so it stays playable if Talon dies while
recording. Stopping sends ffmpeg "q", then three short steps run as child
processes: ffprobe reads the capture's length, ffmpeg copies it into one
faststart MP4 (cutting the spoken "record stop"), and osascript puts that
file on the clipboard. `tick()` only polls those children, like
quota_run.QuotaRunner: no Python thread is started and nothing waits on them.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path

# X's Post video limits for an account without Premium, from
# docs.x.com/x-api/media/quickstart/best-practices (read 2026-12-23).
X_MAX_W, X_MAX_H = 1280, 1024
X_MAX_SECONDS = 20 * 60
X_MIN_SECONDS = 0.5
X_MAX_BYTES = 512_000_000  # decimal, the stricter reading of "512 MB"
# Stop with room for the last tick's growth and the final copy's moov index.
SIZE_STOP_BYTES = X_MAX_BYTES - 12_000_000

FPS = 30
# X's recommended minimums; VideoToolbox stays well under the video rate on a still screen.
VIDEO_BITRATE = "5M"
AUDIO_BITRATE = "128k"
# avfoundation's name for the main display; its device index moves when cameras come and go.
SCREEN = "Capture screen 0"
DEFAULT_MIC = "default"

# Seconds also cut before "record stop" began, and the longest stretch the
# cut may take: a word start further back than this is not this phrase's.
TRIM_MARGIN = 0.15
MAX_TRIM = 10.0
# A capture that dies this soon after starting is retried once with the
# system default microphone (Talon's microphone name may not be one
# avfoundation knows).
STARTUP_GRACE = 3.0

STOP_TIMEOUT = 10.0
PROBE_TIMEOUT = 15.0
FINISH_TIMEOUT = 300.0
COPY_TIMEOUT = 15.0

# Talon's GUI environment lacks the login shell's PATH; ffmpeg comes from
# Homebrew or nix-darwin.
TOOL_DIRS = [
    "/opt/homebrew/bin",
    "/usr/local/bin",
    "/run/current-system/sw/bin",
    f"/etc/profiles/per-user/{os.environ.get('USER', '')}/bin",
    str(Path.home() / ".nix-profile" / "bin"),
]

# Scaling runs on VideoToolbox: on the MacBook's 3456x2234 screen ffmpeg used
# about 10% of a core this way and 43% with the software scaler. The width
# fits the screen inside X_MAX_W x X_MAX_H; h=-2 keeps the aspect, even.
# setsar takes no hardware frames in ffmpeg 8.1 (Homebrew's), so the small
# scaled frame comes back to memory first.
VIDEO_FILTER = ",".join(
    [
        f"fps={FPS}",
        "format=nv12",
        "hwupload",
        f"scale_vt=w='trunc(min({X_MAX_W},iw*{X_MAX_H}/ih)/2)*2':h=-2",
        "hwdownload",
        "format=nv12",
        "setsar=1",
    ]
)
HW_DEVICE = ["-init_hw_device", "videotoolbox=vt", "-filter_hw_device", "vt"]

# Writes an NSURL file URL, as Finder's Copy does: public.file-url plus the
# legacy NSFilenamesPboardType. Talon's clip.MimeData.urls writes only
# public.url, which browsers paste as text, not as a file.
COPY_FILE_JXA = """
function run(argv) {
  ObjC.import("AppKit");
  var pb = argv.length > 1 ? $.NSPasteboard.pasteboardWithName(argv[1])
                           : $.NSPasteboard.generalPasteboard;
  pb.clearContents;
  return pb.writeObjects($([$.NSURL.fileURLWithPath(argv[0])])) ? "ok" : "failed";
}
"""


def find_tool(name, path=None):
    """Absolute path to `name` on PATH plus TOOL_DIRS, else None."""
    parts = (os.environ.get("PATH", "") if path is None else path).split(os.pathsep)
    parts += [d for d in TOOL_DIRS if d not in parts]
    return shutil.which(name, path=os.pathsep.join(p for p in parts if p))


def mic_device(talon_mic):
    """avfoundation audio device for Talon's active microphone name."""
    name = (talon_mic or "").strip()
    if name in ("", "None", "System Default"):
        return DEFAULT_MIC
    return name


def avfoundation_input(mic):
    return [
        "-f",
        "avfoundation",
        "-capture_cursor",
        "1",
        "-framerate",
        str(FPS),
        "-pixel_format",
        "nv12",
        "-i",
        f"{SCREEN}:{mic}",
    ]


def encode_args():
    """Encoder settings for the capture; X needs H.264 High, YUV 4:2:0,
    progressive, square pixels, no open GOP and AAC LC mono or stereo."""
    return [
        "-vf",
        VIDEO_FILTER,
        "-c:v",
        "h264_videotoolbox",
        "-profile:v",
        "high",
        "-b:v",
        VIDEO_BITRATE,
        "-maxrate",
        "8M",
        "-bufsize",
        "16M",
        "-bf",
        "0",  # no B-frames: closed GOPs, and the final copy can cut on any frame
        "-g",
        str(FPS * 2),
        "-realtime",
        "1",
        "-color_range",
        "tv",
        "-colorspace",
        "bt709",
        "-color_primaries",
        "bt709",
        "-color_trc",
        "bt709",
        "-c:a",
        "aac",
        "-b:a",
        AUDIO_BITRATE,
        "-ar",
        "48000",
        "-ac",
        "2",
        "-t",
        str(X_MAX_SECONDS),
        "-movflags",
        "+frag_keyframe+empty_moov+default_base_moof",
    ]


def capture_argv(ffmpeg, input_args, out):
    return [
        ffmpeg,
        "-hide_banner",
        "-nostats",
        "-y",
        *HW_DEVICE,
        *input_args,
        *encode_args(),
        str(out),
    ]


def probe_argv(ffprobe, path):
    return [
        ffprobe,
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "csv=p=0",
        str(path),
    ]


def finish_argv(ffmpeg, src, dst, keep=None):
    cut = ["-t", f"{keep:.3f}"] if keep else []
    return [
        ffmpeg,
        "-hide_banner",
        "-v",
        "error",
        "-y",
        "-i",
        str(src),
        "-map",
        "0",
        "-c",
        "copy",
        *cut,
        "-movflags",
        "+faststart",
        str(dst),
    ]


def copy_argv(path, pasteboard=None):
    argv = ["/usr/bin/osascript", "-l", "JavaScript", "-e", COPY_FILE_JXA, str(path)]
    return [*argv, pasteboard] if pasteboard else argv


def keep_seconds(duration, stopped_at, phrase_start, margin=TRIM_MARGIN):
    """Seconds of the capture to keep so the spoken "record stop" is cut.

    The capture ends at `stopped_at`; "record stop" began at `phrase_start`
    (both time.perf_counter, the clock of Talon's word timings). None keeps
    the whole capture: no timing (a mimic), a start too far back, or too
    little left for X.
    """
    if duration is None or phrase_start is None:
        return None
    tail = stopped_at - phrase_start
    if not 0 < tail <= MAX_TRIM:
        return None
    keep = duration - tail - margin
    return keep if keep >= X_MIN_SECONDS else None


def recording_paths(folder, now):
    """(capture, final) paths for a recording that starts at `now`."""
    stamp = now.strftime("%Y-%m-%d %H-%M-%S")
    for n in range(1, 100):
        name = stamp if n == 1 else f"{stamp} {n}"
        final = folder / f"{name}.mp4"
        capture = folder / f"{name} capture.mp4"
        if not final.exists() and not capture.exists():
            return capture, final
    raise FileExistsError(f"too many recordings named {stamp}")


def format_length(seconds):
    s = round(seconds or 0)
    return f"{s // 60}:{s % 60:02d}"


def format_size(n):
    return f"{n / 1_000_000:.1f} MB" if n < 1_000_000_000 else f"{n / 1e9:.2f} GB"


class Event:
    """What changed on a tick: kind is "fallback", "limit", "saved" or "failed"."""

    __slots__ = ("kind", "log", "message", "path", "seconds", "size")

    def __init__(self, kind, message="", path=None, seconds=None, size=None, log=None):
        self.kind, self.message, self.path = kind, message, path
        self.seconds, self.size, self.log = seconds, size, log

    def __repr__(self):
        return f"Event({self.kind!r}, {self.message!r}, {self.path!r})"


IDLE, RECORDING, STOPPING, PROBING, FINISHING, COPYING = (
    "idle",
    "recording",
    "stopping",
    "probing",
    "finishing",
    "copying",
)


class Recorder:
    def __init__(
        self,
        folder,
        ffmpeg=None,
        ffprobe=None,
        input_fn=avfoundation_input,
        copy_fn=copy_argv,
        popen=subprocess.Popen,
        clock=time.perf_counter,
        now=datetime.now,
    ):
        self.folder = Path(folder)
        self._ffmpeg, self._ffprobe = ffmpeg, ffprobe
        self._input_fn, self._copy_fn = input_fn, copy_fn
        self._popen, self._clock, self._now = popen, clock, now
        self.state = IDLE
        self.mic = None
        self.capture = self.final = None
        self._proc = None
        self._log = self._out = None
        self._step_started = self._started = 0.0
        self._stopped_at = self._phrase_start = None
        self._kept = None
        self._fell_back = False

    @property
    def idle(self):
        return self.state == IDLE

    # ── commands ──

    def start(self, mic):
        """Begin recording. Returns None, or an error message."""
        if self.state != IDLE:
            return "busy"
        self._ffmpeg = self._ffmpeg or find_tool("ffmpeg")
        if not self._ffmpeg:
            return (
                "ffmpeg is not installed (looked on PATH and in "
                + ", ".join(TOOL_DIRS[:3])
                + ")"
            )
        self._ffprobe = self._ffprobe or find_tool(
            "ffprobe", os.path.dirname(self._ffmpeg)
        )
        if not self._ffprobe:
            return "ffprobe is not installed next to " + self._ffmpeg
        self.folder.mkdir(parents=True, exist_ok=True)
        self.capture, self.final = recording_paths(self.folder, self._now())
        self._fell_back = False
        self._stopped_at = self._phrase_start = self._kept = None
        err = self._launch_capture(mic)
        if err:
            return err
        self.state = RECORDING
        return None

    def stop(self, phrase_start=None):
        """End the recording. False when nothing is recording."""
        if self.state != RECORDING:
            return False
        self._phrase_start = phrase_start
        self._send_quit()
        return True

    # ── polling ──

    def tick(self):
        """Advance at most one step. Returns an Event or None."""
        try:
            return self._tick()
        except Exception as e:
            return self._fail(f"{type(e).__name__}: {e}")

    def _tick(self):
        if self.state == RECORDING:
            return self._tick_recording()
        if self.state == IDLE:
            return None
        rc = self._proc.poll()
        if rc is None:
            return self._check_timeout()
        if self.state == STOPPING:
            return self._after_capture(rc)
        if self.state == PROBING:
            return self._after_probe(rc)
        if self.state == FINISHING:
            return self._after_finish(rc)
        return self._after_copy(rc)

    def _tick_recording(self):
        rc = self._proc.poll()
        if rc is None:
            with contextlib.suppress(OSError):
                if self.capture.stat().st_size >= SIZE_STOP_BYTES:
                    self._send_quit()
                    return Event("limit", "X's 512 MB limit")
            return None
        self._close_stdin()
        if rc == 0:
            # ffmpeg's own -t ended it at X_MAX_SECONDS.
            self._stopped_at = self._clock()
            self._start_probe()
            return Event("limit", f"X's {X_MAX_SECONDS // 60}-minute limit")
        early = self._clock() - self._started < STARTUP_GRACE
        if early and not self._fell_back and self.mic != DEFAULT_MIC:
            tried = self.mic
            self._close_files()
            self._fell_back = True
            with contextlib.suppress(OSError):
                self.capture.unlink()
            err = self._launch_capture(DEFAULT_MIC)
            if err:
                return self._fail(err)
            return Event(
                "fallback", f'"{tried}" did not open; using the default microphone'
            )
        return self._fail("ffmpeg stopped: " + self._log_tail())

    def _after_capture(self, rc):
        if not self.capture.exists() or self.capture.stat().st_size == 0:
            return self._fail(f"ffmpeg wrote no video (exit {rc}): " + self._log_tail())
        self._start_probe()
        return None

    def _after_probe(self, rc):
        duration = None
        if rc == 0:
            with contextlib.suppress(ValueError, OSError):
                duration = float(Path(self._out).read_text().strip())
        keep = keep_seconds(duration, self._stopped_at, self._phrase_start)
        self._kept = keep if keep is not None else duration
        self._run(FINISHING, finish_argv(self._ffmpeg, self.capture, self.final, keep))
        return

    def _after_finish(self, rc):
        if rc != 0 or not self.final.exists():
            return self._fail(f"could not write {self.final.name}: " + self._log_tail())
        with contextlib.suppress(OSError):
            self.capture.unlink()
        self._run(COPYING, self._copy_fn(self.final))
        return None

    def _after_copy(self, rc):
        out = ""
        with contextlib.suppress(OSError):
            out = Path(self._out).read_text().strip()
        path, seconds = self.final, self._kept
        size = path.stat().st_size
        self._reset()
        if rc != 0 or out != "ok":
            return Event(
                "failed",
                f"saved {path.name} but could not copy it (osascript: {out or rc})",
                path,
                seconds,
                size,
            )
        return Event("saved", path=path, seconds=seconds, size=size)

    def _check_timeout(self):
        limit = {
            STOPPING: STOP_TIMEOUT,
            PROBING: PROBE_TIMEOUT,
            FINISHING: FINISH_TIMEOUT,
            COPYING: COPY_TIMEOUT,
        }[self.state]
        waited = self._clock() - self._step_started
        if waited < limit:
            return None
        if self.state == STOPPING:
            # The fragments written so far are complete; only the last one is lost.
            self._proc.kill()
            self._proc.wait()
            return self._after_capture(-9)
        self._proc.kill()
        self._proc.wait()
        return self._fail(f"{self.state} took over {limit:.0f}s")

    # ── children ──

    def _launch_capture(self, mic):
        self.mic = mic
        argv = capture_argv(self._ffmpeg, self._input_fn(mic), self.capture)
        fd, self._log = tempfile.mkstemp(prefix="screen-record-", suffix=".log")
        try:
            with os.fdopen(fd, "w") as log:
                self._proc = self._popen(
                    argv,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=log,
                )
        except OSError as e:
            self._close_files()
            return f"could not run ffmpeg: {e}"
        self._started = self._step_started = self._clock()
        return None

    def _send_quit(self):
        self._stopped_at = self._clock()
        self.state = STOPPING
        self._step_started = self._stopped_at
        try:
            self._proc.stdin.write(b"q")
            self._proc.stdin.close()
        except (OSError, ValueError):
            self._proc.terminate()

    def _close_stdin(self):
        with contextlib.suppress(OSError, AttributeError, ValueError):
            self._proc.stdin.close()

    def _start_probe(self):
        self._run(PROBING, probe_argv(self._ffprobe, self.capture))

    def _run(self, state, argv):
        """One finishing step: stdout to a temp file, stderr to the log."""
        if self._out:
            with contextlib.suppress(OSError):
                os.unlink(self._out)
        fd, self._out = tempfile.mkstemp(prefix="screen-record-", suffix=".out")
        with os.fdopen(fd, "w") as out, open(self._log, "a") as log:
            self._proc = self._popen(
                argv, stdin=subprocess.DEVNULL, stdout=out, stderr=log
            )
        self.state = state
        self._step_started = self._clock()

    def _log_tail(self, lines=2):
        try:
            text = Path(self._log).read_text(errors="replace")
        except (OSError, TypeError):
            return "no log"
        tail = [ln.strip() for ln in text.splitlines() if ln.strip()][-lines:]
        return " | ".join(tail) or "no log"

    def _fail(self, message):
        """Reset to idle. A capture with something in it stays (it plays as
        is) and the Event names it; an empty one is deleted."""
        log = self._log
        if self._proc:
            self._close_stdin()
            if self._proc.poll() is None:
                self._proc.kill()
                self._proc.wait()
        path = None
        with contextlib.suppress(OSError, TypeError):
            if self.capture.stat().st_size > 0:
                path = self.capture
            else:
                self.capture.unlink()
        self._reset(keep_log=True)
        return Event("failed", message, path, log=log)

    def _close_files(self, keep_log=False):
        if self._log and not keep_log:
            with contextlib.suppress(OSError):
                os.unlink(self._log)
        if self._out:
            with contextlib.suppress(OSError):
                os.unlink(self._out)
        self._log = self._out = None

    def _reset(self, keep_log=False):
        self._close_files(keep_log)
        self._proc = None
        self.state = IDLE
