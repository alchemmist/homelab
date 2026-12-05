"""One direct DNS/TCP/TLS sample per resolved address. Sends no HTTP or bot data."""

import json
import socket
import ssl
import subprocess
import sys
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic, sleep
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Iterator


def elapsed(start: float) -> float:
    """Report milliseconds elapsed since one monotonic start mark."""
    return round((monotonic() - start) * 1000, 1)


def _resolved_rows(
    rows: object,
) -> "list[tuple[socket.AddressFamily, object, object, object, tuple[object, ...]]]":
    """Validate resolver rows into socket-ready address tuples."""
    if not isinstance(rows, list) or not rows:
        msg = "expected resolved addresses"
        raise ValueError(msg)
    return [
        (
            socket.AddressFamily(cast("int", row[0])),
            row[1],
            row[2],
            row[3],
            tuple(cast("list[object]", row[4])),
        )
        for row in cast("list[list[object]]", rows)
    ]


def resolve(
    host: str,
) -> "list[tuple[socket.AddressFamily, object, object, object, tuple[object, ...]]]":
    """Resolve one host through a reaped isolated resolver with its own deadline.

    libc getaddrinfo has no portable timeout. Reap the isolated resolver even
    when a nameserver stops answering; a timed-out thread would keep running.
    """
    program = (
        "import json,socket,sys; "
        "print(json.dumps(socket.getaddrinfo(sys.argv[1],443,type=socket.SOCK_STREAM)))"
    )
    try:
        result = subprocess.run(
            [sys.executable, "-c", program, host], capture_output=True, timeout=3, check=False
        )
    except subprocess.TimeoutExpired as exc:
        msg = "DNS deadline"
        raise TimeoutError(msg) from exc
    if result.returncode:
        msg = "resolution failed"
        raise socket.gaierror(msg)
    try:
        return _resolved_rows(json.loads(result.stdout))
    except (ValueError, TypeError) as exc:
        msg = "invalid resolver response"
        raise socket.gaierror(msg) from exc


def samples(host: str, context: ssl.SSLContext) -> "Iterator[dict[str, object]]":
    """Keep each candidate distinct; IPv6 failure does not imply IPv4 failure."""
    row: dict[str, object] = {"utc": datetime.now(UTC).isoformat(), "host": host}
    start = monotonic()
    try:
        addresses = resolve(host)
    except OSError as exc:
        yield {
            **row,
            "dns_ms": elapsed(start),
            "stage": "dns",
            "error": type(exc).__name__,
        }
        return
    row["dns_ms"] = elapsed(start)
    for family, kind, proto, _, address in dict.fromkeys(addresses):
        result: dict[str, object] = {**row, "family": family.name, "ip": address[0]}
        stage = "tcp"
        start = monotonic()
        try:
            with socket.socket(family, cast("int", kind), cast("int", proto)) as sock:
                sock.settimeout(3)
                sock.connect(cast("tuple[str | int, ...]", address))
                result["tcp_ms"] = elapsed(start)
                stage = "tls"
                start = monotonic()
                with context.wrap_socket(sock, server_hostname=host):
                    result["tls_ms"] = elapsed(start)
            yield {**result, "stage": "ok"}
        except OSError as exc:
            yield {
                **result,
                f"{stage}_ms": elapsed(start),
                "stage": stage,
                "error": type(exc).__name__,
            }


def batch(context: ssl.SSLContext) -> "list[dict[str, object]]":
    """Take one complete probe batch for both reviewed targets."""
    return [
        row for target in ("api.telegram.org", "example.com") for row in samples(target, context)
    ]


def periodic(context: ssl.SSLContext) -> None:
    """Publish one bounded rolling window of local per-address diagnostics.

    Per-address diagnostics stay local. No unbounded container logs or IP labels.
    """
    batches: deque[list[dict[str, object]]] = deque(maxlen=120)
    target = Path("/samples/recent.json")
    storage_failed = False
    while True:
        start = monotonic()
        batches.append(batch(context))
        temp = target.with_suffix(".tmp")
        try:
            temp.write_text(json.dumps(list(batches)))
            temp.replace(target)
        except OSError as exc:
            if not storage_failed:
                print("sample publication failed:", type(exc).__name__, file=sys.stderr, flush=True)
            storage_failed = True
        else:
            storage_failed = False
        # Skip missed ticks rather than immediately launching a catch-up batch.
        sleep(30 - ((monotonic() - start) % 30))


if __name__ == "__main__":
    tls = ssl.create_default_context()
    if sys.argv[1:] == ["--periodic"]:
        periodic(tls)
    else:
        for sample in batch(tls):
            print(json.dumps(sample), flush=True)
