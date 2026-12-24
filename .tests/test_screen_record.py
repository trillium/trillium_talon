"""record start / record stop: an MP4 X accepts, on the clipboard as a file.

The ask: "record my voice and my screen and turn it into a pasteable MP4 so
that I can paste it into X", gated behind the Talon commands "record start"
and "record stop". X's limits are docs.x.com's media best practices
(2026-12-23). The end-to-end test swaps only avfoundation for lavfi sources at
the MacBook's real display size (3456x2234, read with system_profiler) and a
named pasteboard for the clipboard; every other step is the real ffmpeg,
ffprobe and osascript run.
"""

import importlib
import json
import struct
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

import pytest

from trillium.screen_record import record_core as rc

MACBOOK_SCREEN = "3456x2234"


def _ffmpeg_with_videotoolbox():
    ffmpeg = rc.find_tool("ffmpeg")
    if sys.platform != "darwin" or not ffmpeg:
        return None
    out = subprocess.run(
        [ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True
    ).stdout
    return ffmpeg if "h264_videotoolbox" in out else None


FFMPEG = _ffmpeg_with_videotoolbox()


def top_level_boxes(path):
    kinds = []
    with open(path, "rb") as f:
        while header := f.read(8):
            size, kind = struct.unpack(">I4s", header)
            if size == 1:
                size = struct.unpack(">Q", f.read(8))[0] - 8
            kinds.append(kind.decode())
            if size == 0:
                break
            f.seek(size - 8, 1)
    return kinds


def probe(ffprobe, path):
    out = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    data = json.loads(out)
    streams = {s["codec_type"]: s for s in data["streams"]}
    return streams["video"], streams["audio"], float(data["format"]["duration"])


def media_seconds(ffprobe, path):
    """Seconds of media in a capture ffmpeg is still writing; 0.0 until the
    first fragment lands, since ffmpeg holds back the empty moov until then."""
    out = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "csv=p=0",
            str(path),
        ],
        capture_output=True,
        text=True,
    ).stdout.strip()
    try:
        return float(out)
    except ValueError:
        return 0.0


def pasteboard_file_url(name):
    script = (
        "ObjC.import('AppKit'); var pb = $.NSPasteboard.pasteboardWithName("
        + json.dumps(name)
        + "); var u = pb.stringForType('public.file-url'); pb.releaseGlobally; u ? ObjC.unwrap(u) : ''"
    )
    return subprocess.run(
        ["osascript", "-l", "JavaScript", "-e", script], capture_output=True, text=True
    ).stdout.strip()


def pasteboard_reachable():
    """Whether this process can open any pasteboard.

    A process outside the login session, such as a shell that launchd's
    system domain started, gets nil for every NSPasteboard; the copy script
    then fails with "pb.writeObjects is not a function" although it works
    in Talon, which runs in the login session.
    """
    script = (
        "ObjC.import('AppKit'); var pb = $.NSPasteboard.pasteboardWithUniqueName;"
        + " var ok = !pb.isNil(); if (ok) pb.releaseGlobally; ok ? 'ok' : 'nil'"
    )
    return (
        subprocess.run(
            ["osascript", "-l", "JavaScript", "-e", script],
            capture_output=True,
            text=True,
        ).stdout.strip()
        == "ok"
    )


def screen_and_voice_stand_in(_mic):
    live = ["-re", "-f", "lavfi", "-i"]
    return [
        *live,
        f"testsrc2=size={MACBOOK_SCREEN}:rate=30",
        *live,
        "sine=frequency=220:sample_rate=48000",
    ]


@pytest.mark.skipif(FFMPEG is None, reason="needs macOS ffmpeg with h264_videotoolbox")
def test_record_stop_leaves_an_x_ready_mp4_on_the_clipboard(tmp_path):
    if not pasteboard_reachable():
        pytest.skip(
            "needs the login session's pasteboard: this process runs outside it"
            + " (launchctl managername is not Aqua); run it from Terminal"
        )
    pasteboard = f"screen-record-test-{time.time_ns()}"
    recorder = rc.Recorder(
        tmp_path,
        input_fn=screen_and_voice_stand_in,
        copy_fn=lambda path: rc.copy_argv(path, pasteboard=pasteboard),
    )
    assert recorder.start("RØDE Connect Stream") is None
    ffprobe = rc.find_tool("ffprobe")
    # Wait on the capture's own media, not the clock: on a starved CPU the
    # lavfi stand-in falls behind real time (under taskpolicy -c background,
    # 3 s of waiting left 0.75 to 1.35 s of media, too little to trim). The
    # first fragment ends at the 2 s keyframe, leaving 0.85 s after the cut.
    deadline = time.monotonic() + 60
    while media_seconds(ffprobe, recorder.capture) < 2.0:
        assert time.monotonic() < deadline, "no fragment in 60 s"
        time.sleep(0.1)
    # "record stop" began 1.0 s before its action ran.
    assert recorder.stop(phrase_start=time.perf_counter() - 1.0)
    captured = None
    event = None
    deadline = time.monotonic() + 30
    while event is None and time.monotonic() < deadline:
        time.sleep(0.05)
        event = recorder.tick()
        if captured is None and recorder.state == rc.PROBING:
            # lavfi under -re runs ahead of the clock, so read the capture's own length.
            captured = probe(ffprobe, recorder.capture)[2]

    assert event is not None and event.kind == "saved", event
    assert recorder.idle
    final = event.path
    assert final.parent == tmp_path and final.suffix == ".mp4"
    assert [p.name for p in tmp_path.iterdir()] == [
        final.name
    ]  # the capture file is gone

    video, audio, duration = probe(ffprobe, final)
    assert (video["codec_name"], video["profile"], video["pix_fmt"]) == (
        "h264",
        "High",
        "yuv420p",
    )
    assert (video["width"], video["height"]) == (
        1280,
        828,
    )  # 3456x2234 fit inside 1280x1024
    assert video["field_order"] == "progressive"
    assert video["sample_aspect_ratio"] == "1:1"
    assert video["r_frame_rate"] == "30/1"
    assert video["has_b_frames"] == 0
    assert (
        audio["codec_name"],
        audio["profile"],
        audio["channels"],
        audio["sample_rate"],
    ) == ("aac", "LC", 2, "48000")
    boxes = top_level_boxes(final)
    assert boxes.index("moov") < boxes.index("mdat")  # faststart
    # The capture less the 1.0 s phrase and the 0.15 s margin, to the frame.
    assert duration == pytest.approx(captured - 1.15, abs=1 / 30)
    assert event.seconds == pytest.approx(duration, abs=0.1)

    url = pasteboard_file_url(pasteboard)
    assert (
        Path(urllib.parse.unquote(urllib.parse.urlparse(url).path)).resolve()
        == final.resolve()
    )


def test_record_stop_cuts_the_spoken_command_from_the_end():
    # 4.576 s is ffprobe's reading of a 5 s capture on the MacBook.
    assert rc.keep_seconds(4.576, stopped_at=100.0, phrase_start=98.8) == pytest.approx(
        3.226
    )


def test_untimed_or_stale_phrases_keep_the_whole_recording():
    assert (
        rc.keep_seconds(4.576, stopped_at=100.0, phrase_start=None) is None
    )  # mimic: no word timing
    assert (
        rc.keep_seconds(60.0, stopped_at=100.0, phrase_start=70.0) is None
    )  # a start 30 s back is an earlier phrase's: cutting it would lose half the minute
    assert (
        rc.keep_seconds(1.0, stopped_at=100.0, phrase_start=99.2) is None
    )  # 0.05 s left, X needs 0.5 s


def test_the_voice_comes_from_talons_microphone():
    assert rc.mic_device("RØDE Connect Stream") == "RØDE Connect Stream"
    assert rc.mic_device("System Default") == rc.DEFAULT_MIC
    assert rc.mic_device("None") == rc.DEFAULT_MIC


@pytest.fixture
def glue(monkeypatch, talon_actions):
    import talon

    notices = []
    talon_actions.register_test_action(
        "user", "notify", lambda message, level=0, duration=5: notices.append(message)
    )
    talon_actions.register_test_action(
        "sound", "active_microphone", lambda: "RØDE Connect Stream"
    )
    mod = importlib.import_module("trillium.screen_record.screen_record")
    monkeypatch.setattr(mod, "play", lambda path: None)
    monkeypatch.setattr(
        mod, "_recorder", rc.Recorder("/nonexistent", ffmpeg="/nonexistent/ffmpeg")
    )
    talon.Cron.reset()
    mod.notices = notices
    return mod


def test_missing_screen_recording_names_the_setting_and_records_nothing(
    glue, monkeypatch
):
    opened = []
    monkeypatch.setattr(glue.mac_access, "screen_allowed", lambda: False)
    monkeypatch.setattr(glue.mac_access, "request_screen", lambda: False)
    monkeypatch.setattr(glue.mac_access, "open_pane", opened.append)

    glue.actions.user.screen_record_start()

    setting = (
        "System Settings > Privacy & Security > Screen & System Audio Recording > Talon"
    )
    assert glue.notices == [f"Recording needs Screen Recording for Talon: {setting}."]
    assert opened == [
        "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"
    ]
    assert glue._recorder.idle


def test_denied_microphone_names_the_setting_and_records_nothing(glue, monkeypatch):
    opened = []
    monkeypatch.setattr(glue.mac_access, "screen_allowed", lambda: True)
    monkeypatch.setattr(glue.mac_access, "mic_status", lambda: glue.mac_access.DENIED)
    monkeypatch.setattr(glue.mac_access, "open_pane", opened.append)

    glue.actions.user.screen_record_start()

    assert glue.notices == [
        "Recording needs the microphone for Talon: System Settings > Privacy & Security > Microphone > Talon."
    ]
    assert opened == [
        "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone"
    ]
    assert glue._recorder.idle


def test_record_stop_with_nothing_running_says_so(glue):
    glue.actions.user.screen_record_stop()
    assert glue.notices == ["No recording is running."]


@pytest.mark.skipif(FFMPEG is None, reason="needs macOS ffmpeg from Homebrew or nix")
def test_tools_are_found_outside_talons_gui_path():
    # Talon's GUI environment has PATH=/usr/bin:/bin:/usr/sbin:/sbin.
    found = rc.find_tool("ffmpeg", path="/usr/bin:/bin:/usr/sbin:/sbin")
    assert found and Path(found).parent.as_posix() in rc.TOOL_DIRS
