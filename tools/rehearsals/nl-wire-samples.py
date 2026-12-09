#!/usr/bin/env python3
"""Capture wire-level ping liveness samples from both nl wire protocol peers."""

import pathlib
import runpy
import subprocess
import threading
import time

m = runpy.run_path("/run/wire-peer.py")
stop = pathlib.Path("/run/wire-monitor-stop")
assert not stop.exists()
path = pathlib.Path("/run/wire-samples")
lock = threading.Lock()


def observe(client: list[str]) -> None:
    """Sample both peers from inside the probe context until stopped."""
    with path.open("x") as out:

        def traffic(proto: str, ip: str) -> None:
            while not stop.exists():
                p = subprocess.run(
                    [*client, "ping", "-n", "-c", "1", "-W", "1", ip],
                    capture_output=True,
                    timeout=3,
                    check=False,
                )
                with lock:
                    out.write(f"{proto} {time.monotonic():.6f} {int(p.returncode == 0)}\n")
                    out.flush()
                time.sleep(0.15)

        ts = [
            threading.Thread(target=traffic, args=pair)
            for pair in [("wg", "198.18.11.1"), ("awg", "198.18.12.1")]
        ]
        for t in ts:
            t.start()
        for t in ts:
            t.join(70)
        assert all(not t.is_alive() for t in ts)


with m["peer"]("91.189.82.238") as probe:
    try:
        probe(observe)
    finally:
        m["command"]("ip", "link", "del", "wgtest")
