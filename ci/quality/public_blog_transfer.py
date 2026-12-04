"""Bounded hosted-runner comparison; never retries or changes a route or an MTU."""

import hashlib
import json
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor

HOSTS = ("alchemmist.xyz", "www.alchemmist.xyz")
IPS = ("109.173.40.247", "109.120.141.60", "91.189.82.238")
MARKER = b"<title>Personal blog of Anton Grishin</title>"
LIMIT = 131072


def sample(ip, mode, host="www.alchemmist.xyz"):
    if host not in HOSTS:
        raise ValueError("unexpected blog hostname")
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
        args += ["--range", "0-8191"]
    args += [
        "--write-out",
        "%{stderr}%{http_code} %{http_version} %{size_download} %{time_starttransfer} %{time_total}\\n%header{content-range}\\n%header{content-encoding}",
        f"https://{host}/",
    ]
    r = subprocess.run(args, timeout=18, capture_output=True, check=False)
    m = re.fullmatch(
        rb"(\d{3}) ([0123](?:\.\d)?) (\d{1,8}) (\d{1,2}\.\d{6}) (\d{1,2}\.\d{6})\n([^\r\n]{0,80})\n([^\r\n]{0,16})",
        r.stderr,
    )
    if not m:
        return {"result": "measurement-invalid"}
    status, version, size, first, total, span, encoding = m.groups()
    partial = (
        status == b"206"
        and mode == "range"
        and re.fullmatch(rb"bytes 0-8191/[0-9]+", span)
        and len(r.stdout) == 8192
    )
    full = status == b"200" and MARKER in r.stdout
    ok = not r.returncode and (full or partial) and len(r.stdout) <= LIMIT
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


def main():
    host = os.environ.get("BLOG_HOST", "www.alchemmist.xyz")
    rows = []
    with ThreadPoolExecutor(3) as pool:
        for mode in ("h2", "range", "h1", "gzip"):
            rows.extend(pool.map(lambda ip: sample(ip, mode, host), IPS))
    print(json.dumps({"blogTransfers": rows}, sort_keys=True))
    return int(any(r["result"] != "complete" for r in rows))


if __name__ == "__main__":
    raise SystemExit(main())
