"""Hosted test client; locally fixed source ports allow server-side TCP_INFO correlation."""

import hashlib
import json
import subprocess
import time

from ci.quality.public_blog_transfer import LIMIT, MARKER

HOST = "alchemmist.xyz"


def main() -> int:
    """Probe the hosted transfer page from a ladder of locally fixed source ports."""
    good = True
    for port in range(48951, 48957):
        host = HOST if port % 2 else "www." + HOST
        start = time.time()
        p = subprocess.run(
            [
                "curl",
                "-q",
                "--noproxy",
                "*",
                "--proto",
                "=https",
                "--http2",
                "--resolve",
                f"{host}:443:91.189.82.238",
                "--local-port",
                str(port),
                "--connect-timeout",
                "4",
                "--max-time",
                "12",
                "--max-filesize",
                str(LIMIT),
                "-H",
                "Accept-Encoding: identity",
                "--silent",
                "-w",
                "%{stderr}%{http_code} %{http_version} %{size_download} "
                "%{time_starttransfer} %{time_total}",
                f"https://{host}/",
            ],
            capture_output=True,
            timeout=15,
            check=False,
        )
        stats = p.stderr.decode("ascii").split()
        ok = p.returncode == 0 and stats[:2] == ["200", "2"] and MARKER in p.stdout
        print(
            json.dumps(
                {
                    "port": port,
                    "host": host,
                    "start": start,
                    "end": time.time(),
                    "curl": p.returncode,
                    "stats": stats,
                    "complete": ok,
                    "sha256": hashlib.sha256(p.stdout).hexdigest() if ok else None,
                }
            ),
            flush=True,
        )
        good &= ok
        time.sleep(1)
    return int(not good)


if __name__ == "__main__":
    raise SystemExit(main())
