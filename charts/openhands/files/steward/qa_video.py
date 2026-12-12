"""Encode ONLY sanitized, uniformly sized loopback screenshot pixels.

Never arbitrary uploaded video; every bound below (frame count, encoded
frame size, viewport window, output size) is a policy pin compared against
a value the reviewed payload already carries.
"""

import base64
import io
import subprocess
import tempfile
from pathlib import Path
from typing import IO, cast

from PIL import Image

MIN_FRAMES = 12
MAX_FRAMES = 180
MAX_FRAME_B64 = 180000
MIN_VIEWPORT_WIDTH = 160
MAX_VIEWPORT_WIDTH = 1280
MIN_VIEWPORT_HEIGHT = 120
MAX_VIEWPORT_HEIGHT = 800
MIN_OUTPUT_BYTES = 128
MAX_OUTPUT_BYTES = 6000000


def encode(frames: object, binary: str = "/encoder/ffmpeg") -> bytes:
    """Encode one reviewed 6fps RGB frame loop into a bounded H.264 clip."""
    if not isinstance(frames, list) or not MIN_FRAMES <= len(frames) <= MAX_FRAMES:
        msg = "Need 12..180 real consecutive frames at 6fps"
        raise ValueError(msg)
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "repro.mp4"
        p: subprocess.Popen[bytes] | None = None
        shape: tuple[int, int] | None = None
        stream: IO[bytes] | None = None
        try:
            for b in frames:
                if not isinstance(b, str) or len(b) > MAX_FRAME_B64:
                    msg = "Oversized frame"
                    raise ValueError(msg)
                with Image.open(
                    io.BytesIO(base64.b64decode(b, validate=True)), formats=["JPEG"]
                ) as im:
                    w, h = im.size
                    if not (
                        MIN_VIEWPORT_WIDTH <= w <= MAX_VIEWPORT_WIDTH
                        and MIN_VIEWPORT_HEIGHT <= h <= MAX_VIEWPORT_HEIGHT
                        and w % 2 == h % 2 == 0
                    ):
                        msg = "Bad viewport"
                        raise ValueError(msg)
                    if shape is None:
                        shape = im.size
                        p = subprocess.Popen(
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
                                f"{w}x{h}",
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
                        stream = cast("IO[bytes]", p.stdin)
                    if im.size != shape:
                        msg = "Viewport changed"
                        raise ValueError(msg)
                    cast("IO[bytes]", stream).write(im.convert("RGB").tobytes())
            cast("IO[bytes]", stream).close()
            encoded_size = out.stat().st_size
            if (
                cast("subprocess.Popen[bytes]", p).wait(timeout=40) != 0
                or not MIN_OUTPUT_BYTES < encoded_size <= MAX_OUTPUT_BYTES
            ):
                msg = "Encoder failure/oversize"
                raise ValueError(msg)
            return out.read_bytes()
        finally:
            if p and p.poll() is None:
                p.kill()
                p.wait()
