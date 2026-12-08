"""Versioned alert -> Grafana panels contract. No network, credentials or job mutations."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import re
import struct
import urllib.parse
import zlib
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

MAX_GRAPHS = 16
MAX_ANNOTATION_BYTES = 32768
MAX_PNG_BYTES = 2 * 1024 * 1024
MAX_WINDOW_SECONDS = 7 * 86400
VERSION = 1
MAX_TITLE_CHARS = 160
MAX_VARIABLES = 16
MAX_TIMESTAMP_CHARS = 64
MAX_BINDING_CHARS = 512
RENDER_WIDTH = 1200
RENDER_HEIGHT = 600
CONTROL_CEILING = 32
DELETE_ORD = 127
PNG_HEADER_BYTES = 8
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PNG_CHUNK_OVERHEAD = 12
IHDR_BODY_LENGTH = 13
PNG_BIT_DEPTH = 8
MAX_FILTER_TYPE = 4
CHANNELS_BY_COLOR = {0: 1, 2: 3, 4: 2, 6: 4}
PNG_AUX_CHUNKS = (
    b"PLTE",
    b"tRNS",
    b"cHRM",
    b"gAMA",
    b"iCCP",
    b"sBIT",
    b"sRGB",
    b"bKGD",
    b"pHYs",
    b"tEXt",
    b"zTXt",
    b"iTXt",
    b"tIME",
)
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}\Z")
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")


class GraphError(ValueError):
    """Graph spec or render request rejection carrying a stable error code."""

    def __init__(self, code: str = "INVALID_SPEC") -> None:
        """Store the machine-readable error code as the exception message."""
        self.code = code
        super().__init__(code)


def _object(pairs: Iterable[tuple[str, object]]) -> dict[str, object]:
    out = {}
    for key, value in pairs:
        if key in out:
            raise GraphError
        out[key] = value
    return out


def _int(value: object, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise GraphError
    return value


def _text(value: object, maximum: int) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= maximum:
        raise GraphError
    if any(ord(c) < CONTROL_CEILING or ord(c) == DELETE_ORD for c in value):
        raise GraphError
    return value


def canonical(value: object) -> str:
    """Serialize a value deterministically for digests and storage keys."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def parse_annotation(raw: object) -> list[dict[str, object]]:
    """Missing annotation is compatible. Malformed declarations fail explicitly."""
    if raw is None:
        return []
    if not isinstance(raw, str) or len(raw.encode("utf-8")) > MAX_ANNOTATION_BYTES:
        raise GraphError
    try:
        obj = json.loads(
            raw,
            object_pairs_hook=_object,
            parse_constant=lambda _: (_ for _ in ()).throw(GraphError()),
        )
    except (ValueError, TypeError, RecursionError):
        raise GraphError from None
    if not isinstance(obj, dict) or set(obj) != {"version", "graphs"}:
        raise GraphError
    if type(obj["version"]) is not int or obj["version"] != VERSION:
        raise GraphError
    graphs = obj["graphs"]
    if not isinstance(graphs, list) or not 1 <= len(graphs) <= MAX_GRAPHS:
        raise GraphError
    result, seen = [], set()
    for graph in graphs:
        normalized = validate_graph(graph)
        if normalized["id"] in seen:
            raise GraphError
        seen.add(normalized["id"])
        result.append(normalized)
    return result


def _validate_variables(variables: object) -> dict[str, object]:
    """Normalize variable bindings; reject Grafana-widening literals.

    An instance is never accidentally widened to Grafana
    All/regex selectors.
    """
    if not isinstance(variables, dict) or len(variables) > MAX_VARIABLES:
        raise GraphError
    normalized: dict[str, object] = {}
    for name, binding in variables.items():
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            raise GraphError
        if not isinstance(binding, dict) or set(binding) not in ({"label"}, {"literal"}):
            raise GraphError
        kind = next(iter(binding))
        value = _text(binding[kind], MAX_BINDING_CHARS)
        if kind == "label" and not _NAME.fullmatch(value):
            raise GraphError
        if kind == "literal" and value in ("All", "$__all", ".*"):
            raise GraphError
        normalized[name] = {kind: value}
    return normalized


def validate_graph(graph: object) -> dict[str, object]:
    """Validate and normalize one declared graph specification."""
    required = {"id", "title", "dashboard_uid", "panel_id", "variables"}
    optional = {"before_seconds", "after_seconds"}
    if (
        not isinstance(graph, dict)
        or not required <= graph.keys()
        or graph.keys() - required - optional
    ):
        raise GraphError
    for key in ("id", "dashboard_uid"):
        if not isinstance(graph[key], str) or not _ID.fullmatch(graph[key]):
            raise GraphError
    _text(graph["title"], MAX_TITLE_CHARS)
    _int(graph["panel_id"], 1, 2**31 - 1)
    before = _int(graph.get("before_seconds", 1800), 1, MAX_WINDOW_SECONDS)
    after = _int(graph.get("after_seconds", 300), 0, MAX_WINDOW_SECONDS)
    if before + after > MAX_WINDOW_SECONDS:
        raise GraphError
    normalized = _validate_variables(graph["variables"])
    return {**graph, "variables": normalized, "before_seconds": before, "after_seconds": after}


def timestamp_ms(value: object) -> int:
    """Convert one RFC3339 timestamp into bounded milliseconds since the epoch."""
    if not isinstance(value, str) or len(value) > MAX_TIMESTAMP_CHARS:
        msg = "INVALID_TIMESTAMP"
        raise GraphError(msg)
    try:
        parsed = dt.datetime.fromisoformat(value)
    except (ValueError, OverflowError, OSError):
        msg = "INVALID_TIMESTAMP"
        raise GraphError(msg) from None
    if parsed.tzinfo is None:
        msg = "INVALID_TIMESTAMP"
        raise GraphError(msg)
    result = parsed.timestamp() * 1000
    if not math.isfinite(result) or result < 0:
        msg = "INVALID_TIMESTAMP"
        raise GraphError(msg)
    return int(result)


def resolve(
    graph: object,
    labels: object,
    *,
    starts_at: object,
    observed_at: object,
    **options: object,
) -> dict[str, object]:
    """Produce the canonical renderer request for one graph and alert event."""
    status = options.get("status", "firing")
    ends_at = options.get("ends_at")
    purpose = options.get("purpose", "telegram")
    graph = validate_graph(graph)
    before = cast("int", graph["before_seconds"])
    after = cast("int", graph["after_seconds"])
    bindings = cast("dict[str, dict[str, str]]", graph["variables"])
    if (
        not isinstance(labels, dict)
        or status not in ("firing", "resolved")
        or purpose not in ("telegram", "spi")
    ):
        raise GraphError
    start, observed = timestamp_ms(starts_at), timestamp_ms(observed_at)
    if observed < start:
        msg = "INVALID_TIMESTAMP"
        raise GraphError(msg)
    mode, anchor = "onset", start
    if status == "resolved":
        mode, anchor = "resolved", timestamp_ms(ends_at)
        if not start <= anchor <= observed:
            msg = "INVALID_TIMESTAMP"
            raise GraphError(msg)
    elif purpose == "telegram" and observed > start + after * 1000:
        mode, anchor = "ongoing", observed
    variables = {}
    for name, binding in bindings.items():
        value = labels.get(binding["label"]) if "label" in binding else binding["literal"]
        if not isinstance(value, str) or not value.strip() or value in ("All", "$__all", ".*"):
            msg = "MISSING_LABEL"
            raise GraphError(msg)
        variables[name] = _text(value, MAX_BINDING_CHARS)
    from_ms = anchor - before * 1000
    to_ms = min(observed, anchor + after * 1000)
    if from_ms < 0 or to_ms <= from_ms:
        msg = "INVALID_TIMESTAMP"
        raise GraphError(msg)
    result = {
        "version": VERSION,
        "dashboard_uid": graph["dashboard_uid"],
        "panel_id": graph["panel_id"],
        "variables": variables,
        "from_ms": from_ms,
        "to_ms": to_ms,
        "width": RENDER_WIDTH,
        "height": RENDER_HEIGHT,
        "theme": "light",
        "mode": mode,
    }
    result["digest"] = hashlib.sha256(canonical(result).encode("ascii")).hexdigest()
    return result


def render_path(request: Mapping[str, object]) -> str:
    """Build only a Grafana relative path; network origin is server-owned."""
    dashboard_uid = request.get("dashboard_uid")
    if not isinstance(dashboard_uid, str) or not _ID.fullmatch(dashboard_uid):
        raise GraphError
    panel_id = _int(request.get("panel_id"), 1, 2**31 - 1)
    from_ms = _int(request.get("from_ms"), 0, 2**53 - 1)
    to_ms = _int(request.get("to_ms"), from_ms + 1, from_ms + MAX_WINDOW_SECONDS * 1000)
    if (
        request.get("width") != RENDER_WIDTH
        or request.get("height") != RENDER_HEIGHT
        or request.get("theme") != "light"
    ):
        raise GraphError
    variables = request.get("variables")
    if not isinstance(variables, dict) or len(variables) > MAX_VARIABLES:
        raise GraphError
    params = [
        ("panelId", panel_id),
        ("from", from_ms),
        ("to", to_ms),
        ("width", RENDER_WIDTH),
        ("height", RENDER_HEIGHT),
        ("theme", "light"),
        ("tz", "UTC"),
    ]
    for name, value in sorted(variables.items()):
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            raise GraphError
        _text(value, MAX_BINDING_CHARS)
        if value in ("All", "$__all", ".*"):
            msg = "MISSING_LABEL"
            raise GraphError(msg)
        params.append(("var-" + name, value))
    return "/render/d-solo/" + dashboard_uid + "/_?" + urllib.parse.urlencode(params)


def _png_chunk(data: bytes, offset: int) -> tuple[bytes, bytes, int]:
    """Unpack one chunk with bounds and CRC verified; ValueError on any defect."""
    message = "invalid image chunk"
    length = struct.unpack_from(">I", data, offset)[0]
    if offset + length + PNG_CHUNK_OVERHEAD > len(data) or length > MAX_PNG_BYTES:
        raise ValueError(message)
    kind = data[offset + 4 : offset + 8]
    body = data[offset + 8 : offset + 8 + length]
    crc = struct.unpack_from(">I", data, offset + 8 + length)[0]
    if zlib.crc32(kind + body) & 0xFFFFFFFF != crc:
        raise ValueError(message)
    return kind, body, length


def _png_ihdr(chunks: list[bytes], body: bytes, length: int) -> tuple[int, int, int, int, int]:
    """Validate the mandatory first IHDR chunk; ValueError on any deviation."""
    message = "invalid image header"
    if chunks or length != IHDR_BODY_LENGTH:
        raise ValueError(message)
    width, height, depth, color, method, filt, interlace = struct.unpack(">IIBBBBB", body)
    if (
        (width, height) != (RENDER_WIDTH, RENDER_HEIGHT)
        or depth != PNG_BIT_DEPTH
        or color not in CHANNELS_BY_COLOR
        or method
        or filt
        or interlace
    ):
        raise ValueError(message)
    return width, height, depth, color, interlace


def _png_iend(
    body: bytes,
    compressed: bytearray,
    stop: int,
    offset: int,
    length: int,
) -> None:
    """Validate the terminal IEND chunk placement; ValueError otherwise."""
    message = "invalid image end"
    if body or not compressed or offset + PNG_CHUNK_OVERHEAD != stop:
        raise ValueError(message)
    if length:
        raise ValueError(message)


def _scan_png_chunks(data: bytes, state: dict[str, object]) -> None:
    """Walk all chunks updating the scan state; ValueError on contract breaks."""
    message = "invalid image structure"
    while True:
        offset = cast("int", state["offset"])
        if offset >= len(data):
            break
        kind, body, length = _png_chunk(data, offset)
        _absorb_png_chunk(state, stop=len(data), kind=kind, body=body, length=length)
        if cast("bytearray", state["compressed"]) and kind != b"IDAT":
            state["idatEnded"] = True
        cast("list[bytes]", state["chunks"]).append(kind)
        state["offset"] = offset + length + PNG_CHUNK_OVERHEAD
    if not cast("bool", state["ended"]):
        raise ValueError(message)
    if state["width"] is None or state["height"] is None or state["color"] is None:
        raise ValueError(message)


def _absorb_png_chunk(
    state: dict[str, object],
    *,
    stop: int,
    kind: bytes,
    body: bytes,
    length: int,
) -> None:
    """Apply one CRC-validated chunk to the scan state; ValueError on breaks."""
    message = "invalid image composition"
    chunks = cast("list[bytes]", state["chunks"])
    offset = cast("int", state["offset"])
    if not chunks and kind != b"IHDR":
        raise ValueError(message)
    if kind == b"IHDR":
        width, height, depth, color, interlace = _png_ihdr(chunks, body, length)
        state["width"], state["height"], state["color"] = width, height, color
        state["depth"], state["interlace"] = depth, interlace
    elif kind == b"IDAT":
        if cast("bool", state["idatEnded"]):
            raise ValueError(message)
        cast("bytearray", state["compressed"]).extend(body)
    elif kind == b"IEND":
        _png_iend(body, cast("bytearray", state["compressed"]), stop, offset, length)
        state["ended"] = True
    elif kind not in PNG_AUX_CHUNKS:
        raise ValueError(message)


def _verify_png_pixels(state: dict[str, object]) -> None:
    """Inflate IDAT scanlines and bound every filter prefix byte."""
    message = "invalid pixel payload"
    width = cast("int", state["width"])
    height = cast("int", state["height"])
    color = cast("int", state["color"])
    channels = CHANNELS_BY_COLOR[color]
    stride = width * channels + 1
    expected = stride * height
    decoder = zlib.decompressobj()
    pixels = decoder.decompress(bytes(cast("bytearray", state["compressed"])), expected + 1)
    if len(pixels) != expected or not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
        raise ValueError(message)
    if any(pixels[y * stride] > MAX_FILTER_TYPE for y in range(height)):
        raise ValueError(message)


def validate_png(data: object) -> dict[str, object]:
    """Validate bounded PNG structure/CRC and inflated scanlines, not just magic bytes."""
    if not isinstance(data, bytes) or not PNG_HEADER_BYTES <= len(data) <= MAX_PNG_BYTES:
        msg = "IMAGE_LIMIT"
        raise GraphError(msg)
    if data[:PNG_HEADER_BYTES] != PNG_SIGNATURE:
        msg = "INVALID_PNG"
        raise GraphError(msg)
    state: dict[str, object] = {
        "chunks": [],
        "compressed": bytearray(),
        "idatEnded": False,
        "ended": False,
        "offset": PNG_HEADER_BYTES,
        "width": None,
        "height": None,
        "color": None,
        "depth": None,
        "interlace": None,
    }
    try:
        _scan_png_chunks(data, state)
        _verify_png_pixels(state)
    except (ValueError, KeyError, struct.error, zlib.error):
        msg = "INVALID_PNG"
        raise GraphError(msg) from None
    return {
        "mime_type": "image/png",
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "width": state["width"],
        "height": state["height"],
    }
