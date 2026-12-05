"""Encode only sanitized loopback screenshot frames into short MP4 evidence."""

import base64
import io
import subprocess
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import cast

from PIL import Image

MIN_FRAMES = 12
MAX_FRAMES = 180
MAX_FRAME_B64_LENGTH = 180_000
MIN_VIEWPORT_WIDTH = 160
MAX_VIEWPORT_WIDTH = 1280
MIN_VIEWPORT_HEIGHT = 120
MAX_VIEWPORT_HEIGHT = 800
MIN_ENCODED_BYTES = 128
MAX_ENCODED_BYTES = 6_000_000
ENCODER_TIMEOUT_SECONDS = 40


def encode(frames: object, binary: str = "/encoder/ffmpeg") -> bytes:
    """Encode sanitized, uniformly sized frames into one bounded H.264 clip."""
    if not isinstance(frames, list) or not MIN_FRAMES <= len(frames) <= MAX_FRAMES:
        msg = "Need 12..180 real consecutive frames at 6fps"
        raise ValueError(msg)
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "repro.mp4"
        _pipe_frames(frames, binary, out)
        size = out.stat().st_size
        if not MIN_ENCODED_BYTES < size <= MAX_ENCODED_BYTES:
            msg = "Encoder failure/oversize"
            raise ValueError(msg)
        return out.read_bytes()


def _pipe_frames(frames: Sequence[object], binary: str, out: Path) -> None:
    """Decode and stream validated frames into the encoder pipe, killing it on error."""
    process: subprocess.Popen[bytes] | None = None
    shape: tuple[int, int] | None = None
    try:
        for item in frames:
            if not isinstance(item, str) or len(item) > MAX_FRAME_B64_LENGTH:
                msg = "Oversized frame"
                raise ValueError(msg)
            with Image.open(
                io.BytesIO(base64.b64decode(item, validate=True)), formats=["JPEG"]
            ) as im:
                width, height = im.size
                if not (
                    MIN_VIEWPORT_WIDTH <= width <= MAX_VIEWPORT_WIDTH
                    and MIN_VIEWPORT_HEIGHT <= height <= MAX_VIEWPORT_HEIGHT
                    and width % 2 == height % 2 == 0
                ):
                    msg = "Bad viewport"
                    raise ValueError(msg)
                if process is None:
                    shape = (width, height)
                    process = _start_encoder(binary, width, height, out)
                if im.size != shape:
                    msg = "Viewport changed"
                    raise ValueError(msg)
                stdin = process.stdin
                if stdin is None:
                    msg = "Encoder pipe unavailable"
                    raise ValueError(msg)
                stdin.write(im.convert("RGB").tobytes())
        _finish_encoder(process)
    finally:
        if process is not None and process.poll() is None:
            process.kill()
            process.wait()


def _start_encoder(binary: str, width: int, height: int, out: Path) -> subprocess.Popen[bytes]:
    """Start the reviewed fixed-argv ffmpeg encoder reading raw frames from stdin."""
    return subprocess.Popen(
        [
            binary,
            "-nostdin",
            "-loglevel",
            "error",
            "-f",
            "rawvideo",
            "-pixel_format",
            "rgb24",
            "-video_size",
            f"{width}x{height}",
            "-framerate",
            "6",
            "-i",
            "pipe:0",
            "-an",
            "-map_metadata",
            "-1",
            "-threads",
            "2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-crf",
            "24",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(out),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _finish_encoder(process: subprocess.Popen[bytes] | None) -> None:
    """Close the encoder's stdin and fail the clip unless ffmpeg exits cleanly."""
    finished = cast("subprocess.Popen[bytes]", process)
    if finished.stdin is not None:
        finished.stdin.close()
    if finished.wait(timeout=ENCODER_TIMEOUT_SECONDS) != 0:
        msg = "Encoder failure/oversize"
        raise ValueError(msg)
