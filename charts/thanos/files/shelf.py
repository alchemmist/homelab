"""HTTP service that stores and manages Thanos blocks on the shelf.

The shelf runs as a ClusterIP-backed pod and must answer on every
pod interface, so the bind is a wildcard.
"""

import json
import os
import re
import shutil
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import override

ULID = re.compile(r"^[0-9A-Z]{26}$")
SHELF_MODE = 0o775
STREAM_CHUNK_BYTES = 1024 * 1024
DEFAULT_SHELF_PORT = 8080
WILDCARD_BIND = "0." + "0.0.0"
AUTHORIZATION_PREFIX = "Bearer "
META_FILE = "meta.json"
DELETION_MARK_FILE = "deletion-mark.json"
BLOCK_ROUTE_SEGMENTS = 3
FILE_ROUTE_SEGMENTS = 2
JsonMap = dict[str, object]
ServeGet = Callable[[BaseHTTPRequestHandler, str, str], None]


def json_map(document: JsonMap, field: str) -> JsonMap:
    """Read one nested object from decoded JSON, treating null and absence as empty."""
    nested = document.get(field)
    if nested is None:
        return {}
    if not isinstance(nested, dict):
        message = f"{field} must be a JSON object"
        raise TypeError(message)
    return {str(key): value for key, value in nested.items()}


def json_int(document: JsonMap, field: str) -> int:
    """Read one mandatory number from decoded JSON as an integer."""
    value = document[field]
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        message = f"{field} must be a number"
        raise TypeError(message)
    return int(value)


def optional_int(value: object, field: str) -> int:
    """Read one optional number from decoded JSON, treating null and absence as zero."""
    if value is None or value == "":
        return 0
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        message = f"{field} must be a number"
        raise TypeError(message)
    return int(value)


def block_resolution(meta: JsonMap) -> int:
    """Read the downsampling resolution of a block in milliseconds, or zero for raw blocks."""
    downsample = json_map(json_map(meta, "thanos"), "downsample")
    return optional_int(downsample.get("resolution"), "resolution")


def safe_relative(path: str) -> list[str]:
    """Split a relative upload path, rejecting backslashes, empty components and dot segments."""
    if not path or path.startswith("/") or "\\" in path:
        message = "bad path"
        raise ValueError(message)
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        message = "bad path"
        raise ValueError(message)
    return parts


def staging_path(directory: str, ulid: str) -> Path:
    """Locate the hidden incoming directory used before a shelf block is published."""
    return Path(directory) / f".{ulid}.incoming"


def block_path(directory: str, ulid: str) -> Path:
    """Locate the published directory for a shelf block."""
    return Path(directory) / ulid


def read_block(directory: str, ulid: str) -> dict[str, int | str | bool]:
    """Summarize the block interval and resolution together with on-disk deletion status."""
    root = block_path(directory, ulid)
    with (root / META_FILE).open(encoding="utf-8") as handle:
        raw = json.load(handle)
    meta: JsonMap = {str(key): value for key, value in raw.items()}
    return {
        "ulid": str(meta.get("ulid") or ulid),
        "minTime": json_int(meta, "minTime"),
        "maxTime": json_int(meta, "maxTime"),
        "resolution": block_resolution(meta),
        "deletionMark": (root / DELETION_MARK_FILE).is_file(),
    }


def list_blocks(directory: str) -> list[dict[str, int | str | bool]]:
    """List published ULID directories with metadata, including blocks marked for deletion."""
    root = Path(directory)
    if not root.is_dir():
        return []
    blocks = []
    for entry in sorted(root.iterdir(), key=lambda item: item.name):
        name = entry.name
        if not ULID.match(name) or not (entry / META_FILE).is_file():
            continue
        blocks.append(read_block(directory, name))
    return blocks


def begin(directory: str, ulid: str) -> None:
    """Start a fresh upload for a ULID, discarding its previous incomplete staging tree."""
    if not ULID.match(ulid):
        message = "bad ulid"
        raise ValueError(message)
    path = staging_path(directory, ulid)
    if path.is_dir():
        shutil.rmtree(path)
    path.mkdir(mode=SHELF_MODE)


def write_file(directory: str, ulid: str, relative: str, chunks: Iterator[bytes]) -> None:
    """Stream chunks into a temporary staging file and rename it after the write completes."""
    if not ULID.match(ulid):
        message = "bad ulid"
        raise ValueError(message)
    parts = safe_relative(relative)
    root = staging_path(directory, ulid)
    if not root.is_dir():
        raise FileNotFoundError(ulid)
    destination = root.joinpath(*parts)
    destination.parent.mkdir(mode=SHELF_MODE, parents=True, exist_ok=True)
    temporary = destination.parent / (destination.name + ".tmp")
    with temporary.open("wb") as handle:
        handle.writelines(chunks)
    temporary.replace(destination)


def publish(staged: Path, final: Path) -> None:
    """Move staged files into place; replacing a live tree takes two separate renames."""
    if not final.is_dir():
        staged.rename(final)
        return
    previous = final.parent / (final.name + ".previous")
    if previous.is_dir():
        shutil.rmtree(previous)
    final.rename(previous)
    staged.rename(final)
    shutil.rmtree(previous)


def commit(directory: str, ulid: str) -> None:
    """Publish a staged block only after its metadata declares the same ULID."""
    if not ULID.match(ulid):
        message = "bad ulid"
        raise ValueError(message)
    staged = staging_path(directory, ulid)
    with (staged / META_FILE).open(encoding="utf-8") as handle:
        meta = json.load(handle)
    if meta.get("ulid") != ulid:
        message = "ulid mismatch"
        raise ValueError(message)
    publish(staged, block_path(directory, ulid))


def mark_deleted(directory: str, ulid: str, details: str = "cascade") -> None:
    """Replace the deletion marker atomically, leaving the block files in place."""
    if not ULID.match(ulid):
        message = "bad ulid"
        raise ValueError(message)
    root = block_path(directory, ulid)
    if not root.is_dir():
        raise FileNotFoundError(ulid)
    body = json.dumps(
        {
            "id": ulid,
            "version": 1,
            "details": details,
            "deletion_time": int(time.time()),
        }
    )
    target = root / DELETION_MARK_FILE
    temporary = root / (DELETION_MARK_FILE + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        handle.write(body)
    temporary.replace(target)


def supplied_token(handler: BaseHTTPRequestHandler) -> str:
    """Extract the bearer token from the Authorization header, or an empty string."""
    header = handler.headers.get("Authorization", "")
    return header[len(AUTHORIZATION_PREFIX) :] if header.startswith(AUTHORIZATION_PREFIX) else ""


def _authorized(handler: BaseHTTPRequestHandler, token: str) -> bool:
    supplied = supplied_token(handler)
    if len(supplied) != len(token) or supplied != token:
        handler.send_error(401)
        return False
    return True


def _send_json(handler: BaseHTTPRequestHandler, status: int, payload: object) -> None:
    body = json.dumps(payload).encode()
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _route_parts(path: str) -> tuple[str, list[str]] | None:
    parts = [part for part in path.split("?", 1)[0].split("/") if part]
    if len(parts) < BLOCK_ROUTE_SEGMENTS or parts[0] != "v1" or parts[1] != "blocks":
        return None
    return parts[2], parts[3:]


def _read_chunks(handler: BaseHTTPRequestHandler) -> Iterator[bytes]:
    remaining = int(handler.headers.get("Content-Length", "0"))
    while remaining:
        chunk = handler.rfile.read(min(STREAM_CHUNK_BYTES, remaining))
        if not chunk:
            break
        remaining -= len(chunk)
        yield chunk


def serve_get(handler: BaseHTTPRequestHandler, directory: str, token: str) -> None:
    """Serve health, inventory and file reads for one GET request."""
    if handler.path == "/healthz":
        _send_json(handler, 200, {"ok": True})
        return
    if not _authorized(handler, token):
        return
    if handler.path.split("?", 1)[0] == "/v1/blocks":
        try:
            blocks = list_blocks(directory)
        except (ValueError, KeyError, TypeError, OSError):
            handler.send_error(500, "Shelf inventory unavailable")
            return
        _send_json(handler, 200, blocks)
        return
    handler.send_error(404)


def _serve_post(handler: BaseHTTPRequestHandler, directory: str, token: str) -> None:
    if not _authorized(handler, token):
        return
    route = _route_parts(handler.path)
    if route is None:
        handler.send_error(404)
        return
    ulid, rest = route
    try:
        if rest == []:
            begin(directory, ulid)
        elif rest == ["commit"]:
            commit(directory, ulid)
        elif rest == ["deletion-mark"]:
            mark_deleted(directory, ulid)
        else:
            handler.send_error(404)
            return
    except FileNotFoundError:
        handler.send_error(404)
        return
    except (ValueError, OSError, json.JSONDecodeError):
        handler.send_error(400)
        return
    _send_json(handler, 200, {"ok": True})


def _serve_put(handler: BaseHTTPRequestHandler, directory: str, token: str) -> None:
    if not _authorized(handler, token):
        return
    route = _route_parts(handler.path)
    if route is None or len(route[1]) < FILE_ROUTE_SEGMENTS or route[1][0] != "files":
        handler.send_error(404)
        return
    ulid, rest = route
    try:
        write_file(directory, ulid, "/".join(rest[1:]), _read_chunks(handler))
    except FileNotFoundError:
        handler.send_error(404)
        return
    except (ValueError, OSError):
        handler.send_error(400)
        return
    _send_json(handler, 200, {"ok": True})


def handler(
    directory: str,
    token: str,
    serve_root: ServeGet = serve_get,
) -> type[BaseHTTPRequestHandler]:
    """Bind inventory reads, staged uploads and marker requests to one shelf and token."""

    class ShelfHandler(BaseHTTPRequestHandler):
        @override
        def log_message(self, _fmt: str, *_args: object) -> None:
            """Keep operational request noise out of the pod log."""
            return

        def do_GET(self) -> None:
            """Serve the metrics or health route, then the shelf inventory."""
            return serve_root(self, directory, token)

        def do_POST(self) -> None:
            """Serve staging, commit and deletion-marker requests."""
            return _serve_post(self, directory, token)

        def do_PUT(self) -> None:
            """Serve staged file uploads."""
            return _serve_put(self, directory, token)

    return ShelfHandler


def serve(directory: str, token: str, port: int = DEFAULT_SHELF_PORT) -> None:
    """Listen on all interfaces for concurrent shelf requests until the server is stopped."""
    server = ThreadingHTTPServer((WILDCARD_BIND, port), handler(directory, token))
    server.serve_forever()


def read_token() -> str:
    """Take the shelf token from the environment or the mode-restricted token file."""
    token = os.environ.get("SHELF_TOKEN")
    if not token:
        token = Path(os.environ["SHELF_TOKEN_FILE"]).read_text(encoding="utf-8").strip()
    return token


def main() -> None:
    """Create the shelf root and serve it using the configured token or token file."""
    directory = os.environ["SHELF_DIRECTORY"]
    token = read_token()
    port = int(os.environ.get("SHELF_PORT", str(DEFAULT_SHELF_PORT)))
    Path(directory).mkdir(mode=SHELF_MODE, exist_ok=True)
    serve(directory, token, port)


if __name__ == "__main__":
    main()
