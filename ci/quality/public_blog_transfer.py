"""Bounded hosted-runner comparison; never retries or changes a route or an MTU."""

import hashlib
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from functools import partial

from ci.quality.common import raw_command

HOSTS = ("alchemmist.xyz", "www.alchemmist.xyz")
IPS = ("109.173.40.247", "109.120.141.60", "91.189.82.238")
MARKER = b"<title>Personal blog of Anton Grishin</title>"
LIMIT = 131072
RANGE_BYTES = 8192


def sample(ip: str, mode: str, host: str = "www.alchemmist.xyz") -> dict[str, object]:
    """Measure one bounded GET of the blog through the given address and mode."""
    if host not in HOSTS:
        failure = "unexpected blog hostname"
        raise ValueError(failure)
    args = [
        "curl",
        "--disable",
        "--silent",
        "--noproxy",
        "*",
        "--proto",
        "=https",
        "--resolve",
        f"{host}:443:{ip}",
        "--connect-timeout",
        "4",
        "--max-time",
        "15",
        "--max-filesize",
        str(LIMIT),
    ]
    args += ["--http1.1"] if mode == "h1" else ["--http2"]
    args += (
        ["--compressed", "--header", "Accept-Encoding: gzip"]
        if mode == "gzip"
        else ["--header", "Accept-Encoding: identity"]
    )
    if mode == "range":
        args += ["--range", f"0-{RANGE_BYTES - 1}"]
    args += [
        "--write-out",
        "%{stderr}%{http_code} %{http_version} %{size_download}"
        " %{time_starttransfer} %{time_total}\\n"
        "%header{content-range}\\n%header{content-encoding}",
        f"https://{host}/",
    ]
    r = raw_command(args, timeout=18)
    m = re.fullmatch(
        rb"(\d{3}) ([0123](?:\.\d)?) (\d{1,8}) (\d{1,2}\.\d{6}) "
        rb"(\d{1,2}\.\d{6})\n([^\r\n]{0,80})\n([^\r\n]{0,16})",
        r.stderr,
    )
    if not m:
        return {"result": "measurement-invalid"}
    status, version, size, first, total, span, encoding = m.groups()
    rangeful = (
        status == b"206"
        and mode == "range"
        and re.fullmatch(rb"bytes 0-8191/[0-9]+", span)
        and len(r.stdout) == RANGE_BYTES
    )
    full = status == b"200" and MARKER in r.stdout
    ok = not r.returncode and (full or rangeful) and len(r.stdout) <= LIMIT
    return {
        "host": host,
        "ip": ip,
        "mode": mode,
        "result": "complete" if ok else "incomplete",
        "curl": r.returncode,
        "http": int(status),
        "version": version.decode(),
        "bytesOnWire": int(size),
        "firstSeconds": float(first),
        "totalSeconds": float(total),
        "encoding": "gzip" if encoding == b"gzip" else "identity" if not encoding else "other",
        "sha256": hashlib.sha256(r.stdout).hexdigest() if ok else None,
    }


def main() -> int:
    """Compare one bounded transfer per address and mode; nonzero on any gap."""
    host = os.environ.get("BLOG_HOST", "www.alchemmist.xyz")
    rows: list[dict[str, object]] = []
    with ThreadPoolExecutor(3) as pool:
        for mode in ("h2", "range", "h1", "gzip"):
            rows.extend(pool.map(partial(sample, mode=mode, host=host), IPS))
    print(json.dumps({"blogTransfers": rows}, sort_keys=True))
    return int(any(r["result"] != "complete" for r in rows))


if __name__ == "__main__":
    raise SystemExit(main())
