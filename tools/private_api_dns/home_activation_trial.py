"""One disposable Home loopback activation witness; no persistent proxy changes."""

import argparse
import csv
import io
import json
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import tempfile
import time

from proxy_leaf_attestation import checks

SLOTS = ("socrat-0", "socrat-1", "socrat-5")


def observe(root, leaf, challenge):
    if not re.fullmatch("[a-f0-9]{32}", challenge):
        raise ValueError("INVALID_CHALLENGE")
    fragment = checks(leaf)
    root = root.resolve(strict=True)
    if root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise ValueError("PRIVATE_ROOT_REQUIRED")
    with tempfile.TemporaryDirectory(dir=root) as work:
        w = Path(work)
        sock = w / ("s-" + challenge)
        cfg = w / "cfg"
        template = (root / "template").read_text()
        lines = []
        for line in template.splitlines():
            if "bind {{" in line:
                line = "    bind 127.0.0.1:26443"
            if "unless { src {{" in line:
                line = "    tcp-request connection reject unless { src 127.0.0.1/32 }"
            if "    http-check send meth GET" in line:
                lines.append(fragment)
            lines.append(line)
        content = (
            "\n".join(lines)
            .replace("/etc/private-api/", str(root) + "/")
            .replace(
                "maxconn 256",
                f"maxconn 16\n    nbthread 1\n    stats socket {sock} level user",
            )
            + "\n"
        )
        if (
            content.count(fragment) != 1
            or content.count("    bind ") != 1
            or "    bind 127.0.0.1:26443\n" not in content
        ):
            raise ValueError("UNEXPECTED_TRIAL_TEMPLATE")
        cfg.write_text(content)
        proc = subprocess.Popen(
            ["haproxy", "-db", "-f", cfg],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            end = time.monotonic() + 14
            while time.monotonic() < end:
                if proc.poll() is not None:
                    raise ValueError("TRIAL_PROXY_EXITED")
                try:
                    with socket.socket(socket.AF_UNIX) as s:
                        s.settimeout(2)
                        s.connect(str(sock))
                        pid, uid, _ = struct.unpack(
                            "3i",
                            s.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12),
                        )
                        if (pid, uid) != (proc.pid, os.getuid()):
                            raise ValueError("UNEXPECTED_SOCKET_OWNER")
                        s.sendall(b"show stat\n")
                        s.shutdown(socket.SHUT_WR)
                        rows = [
                            r
                            for r in csv.DictReader(
                                io.StringIO(s.makefile("r").read().removeprefix("# "))
                            )
                            if r["pxname"] == "socrat_api" and r["svname"] != "BACKEND"
                        ]
                        if sorted(r["svname"] for r in rows) == sorted(SLOTS) and all(
                            (r["status"], r["check_status"], r["check_code"])
                            == ("UP", "L7OK", "200")
                            for r in rows
                        ):
                            break
                except FileNotFoundError:
                    pass
                time.sleep(0.15)
            else:
                raise ValueError("FRESH_ATTESTED_CHECKS_NOT_READY")
            pem = root / "readyz-client.pem"
            host = "api.socrat.alchemmist.xyz"
            out = subprocess.check_output(
                [
                    "curl",
                    "-q",
                    "--noproxy",
                    "*",
                    "-fsS",
                    "--max-time",
                    "4",
                    "--cacert",
                    root / "cluster-ca.pem",
                    "--cert",
                    pem,
                    "--key",
                    pem,
                    "--resolve",
                    f"{host}:26443:127.0.0.1",
                    f"https://{host}:26443/readyz",
                ]
            )
            if out != b"ok" or proc.poll() is not None:
                raise ValueError("TRIAL_FRONTEND_NOT_READY")
            return {
                "generation": f"home-loopback:{challenge}:{proc.pid}",
                "challenge": challenge,
                "slots": {s: leaf for s in SLOTS},
            }
        finally:
            proc.kill()
            proc.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("leaf")
    parser.add_argument("challenge")
    args = parser.parse_args()
    print(json.dumps(observe(args.root, args.leaf, args.challenge)))
