"""One disposable signed round; controller and DNS deadline share one monotonic clock."""

import argparse
import base64
import json
from pathlib import Path
import sys
from .lease_clock import boot_elapsed
from .source_guard import start_guard

from .leased_source import readback
from .witness_round import WitnessRound


def admit_stage(round_, port, query=readback):
    try:
        marker = (f'"{round_.generation}"',)
        if query(port, "TXT") != marker:
            raise ValueError("STAGE_GENERATION_MISMATCH")
        answers = query(port, "A")
        if query(port, "TXT") != marker:
            raise ValueError("STAGE_CHANGED")
        return round_.finish(round_.generation, answers)
    finally:
        round_.discard()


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
        clock=boot_elapsed,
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
    guard = start_guard(lease.site, a.port, lease.deadline)
    if guard.wait() != 0:
        raise SystemExit("SOURCE_GUARD_FAILED")


if __name__ == "__main__":
    main()
