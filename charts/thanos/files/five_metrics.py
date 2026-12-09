"""Expose only aggregate usage for the live shared 5m bucket."""

import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import shelf

SAMPLE_INTERVAL_SECONDS = 60
SAMPLE_VALID_SECONDS = 180
ALLOCATION_BLOCK_BYTES = 512
METRICS_PATH = "/metrics"
METRICS_CONTENT_TYPE = "text/plain; version=0.0.4"

DirectorySample = tuple[float, int]


def metrics_lines(directory: str, samples: list[DirectorySample]) -> list[str]:
    """Render the headroom gauge and the cached allocation gauge when the sample is fresh."""
    usage = os.statvfs(directory)
    lines = [
        'socrat_five_bucket_available_bytes{backing_node="socrat-0"} '
        f"{usage.f_bavail * usage.f_frsize}\n"
    ]
    fresh = samples[:]
    if fresh and time.monotonic() - fresh[0][0] < SAMPLE_VALID_SECONDS:
        lines.append(
            'socrat_metrics_directory_bytes{node="socrat-0",role="shelf",'
            f'path="/var/lib/socrat-thanos-5m"}} {fresh[0][1]}\n'
        )
    return lines


def serve_metrics(
    handler: BaseHTTPRequestHandler, directory: str, token: str, samples: list[DirectorySample]
) -> None:
    """Serve the usage scrape, or delegate every other GET to the shelf inventory handler."""
    if handler.path != METRICS_PATH:
        shelf.serve_get(handler, directory, token)
        return
    try:
        body = "".join(metrics_lines(directory, samples)).encode()
    except OSError:
        handler.send_error(503)
        return
    handler.send_response(200)
    handler.send_header("Content-Type", METRICS_CONTENT_TYPE)
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def main() -> None:
    """Serve shelf requests and expose fresh cached usage alongside current filesystem headroom.

    Racing compaction must not replace a valid sample with zero.
    """
    root = os.environ["SHELF_DIRECTORY"]
    token = Path(os.environ["SHELF_TOKEN_FILE"]).read_text(encoding="utf-8").strip()
    if not token:
        message = "empty shelf token"
        raise ValueError(message)

    measured: list[DirectorySample] = []

    def sample_size() -> None:
        """Refresh the cached directory allocation once per interval."""
        while True:
            try:
                total = Path(root).lstat().st_blocks * ALLOCATION_BLOCK_BYTES
                for path in Path(root).rglob("*"):
                    total += path.lstat().st_blocks * ALLOCATION_BLOCK_BYTES
                measured[:] = [(time.monotonic(), total)]
            except (OSError, RuntimeError):
                pass
            time.sleep(SAMPLE_INTERVAL_SECONDS)

    threading.Thread(target=sample_size, daemon=True).start()

    def serve_root(handler: BaseHTTPRequestHandler, directory: str, shelf_token: str) -> None:
        """Route this shelf instance's GET requests through the metrics scrape."""
        return serve_metrics(handler, directory, shelf_token, measured)

    port = int(os.environ["SHELF_PORT"])
    server = ThreadingHTTPServer(
        (shelf.WILDCARD_BIND, port), shelf.handler(root, token, serve_root)
    )
    server.serve_forever()


if __name__ == "__main__":
    main()
