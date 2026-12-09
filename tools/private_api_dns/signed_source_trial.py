"""One disposable signed round; controller and DNS deadline share one monotonic clock."""

import argparse
import base64
import json
from pathlib import Path
import sys
import time
import os

from .leased_source import corefile, readback
from .witness_round import WitnessRound


def admit_stage(round_, port, query=readback):
    marker = (f'"{round_.generation}"',)
    if query(port, "TXT") != marker:
        raise ValueError("STAGE_GENERATION_MISMATCH")
    answers = query(port, "A")
    if query(port, "TXT") != marker:
        raise ValueError("STAGE_CHANGED")
    return round_.finish(round_.generation, answers)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("pins", type=Path)
    p.add_argument("generation", type=int)
    p.add_argument("stage", type=int)
    p.add_argument("port", type=int)
    a = p.parse_args()
    if a.stage == a.port or not all(1024 <= n <= 65535 for n in (a.stage, a.port)):
        raise ValueError("INVALID_PORTS")
    r = WitnessRound(
        a.generation,
        {k: bytes.fromhex(v) for k, v in json.loads(a.pins.read_text()).items()},
    )
    print(r.nonce, flush=True)
    for witness, out in json.loads(sys.stdin.readline(8192)).items():
        r.record(
            witness, out["ready"], base64.b64decode(out["signature"], validate=True)
        )
    lease = admit_stage(r, a.stage)
    if not lease:
        print("denied", flush=True)
        return
    fd = os.memfd_create("private-api-trial", 0)
    os.write(fd, corefile(lease.site, a.port).encode())
    os.lseek(fd, 0, os.SEEK_SET)
    # Conservative startup margin, never restart from old signed input.
    remaining = int(lease.deadline - time.monotonic()) - 1
    if remaining < 1:
        raise ValueError("LEASE_TOO_SHORT")
    os.execvp(
        "timeout",
        [
            "timeout",
            "-s",
            "KILL",
            str(remaining),
            "coredns",
            "-conf",
            f"/proc/self/fd/{fd}",
        ],
    )


if __name__ == "__main__":
    main()
