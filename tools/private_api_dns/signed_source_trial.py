"""One disposable signed round; controller and DNS deadline share one monotonic clock."""

import argparse
import base64
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from .lease_clock import boot_elapsed
from .leased_source import UNPRIVILEGED_PORT_MAX, UNPRIVILEGED_PORT_MIN, readback
from .source_guard import start_guard
from .witness_round import WitnessRound

if TYPE_CHECKING:
    from collections.abc import Callable

    from .lease import Lease


def admit_stage(
    round_: "WitnessRound",
    port: int,
    query: "Callable[[int, str], tuple[str, ...]]" = readback,
) -> "Lease | None":
    """Admit one disposable staged round against the live stage port."""
    try:
        marker = (f'"{round_.generation}"',)
        if query(port, "TXT") != marker:
            msg = "STAGE_GENERATION_MISMATCH"
            raise ValueError(msg)
        answers = query(port, "A")
        if query(port, "TXT") != marker:
            msg = "STAGE_CHANGED"
            raise ValueError(msg)
        return round_.finish(round_.generation, answers)
    finally:
        round_.discard()


def main() -> None:
    """Run one signed source trial round from reviewed pin material."""
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("pins", type=Path)
    p.add_argument("generation", type=int)
    p.add_argument("stage", type=int)
    p.add_argument("port", type=int)
    a = p.parse_args()
    if a.stage == a.port or not all(
        UNPRIVILEGED_PORT_MIN <= n <= UNPRIVILEGED_PORT_MAX for n in (a.stage, a.port)
    ):
        msg = "INVALID_PORTS"
        raise ValueError(msg)
    r = WitnessRound(
        a.generation,
        {k: bytes.fromhex(v) for k, v in json.loads(a.pins.read_text()).items()},
        clock=boot_elapsed,
    )
    print(r.nonce, flush=True)
    for witness, out in json.loads(sys.stdin.readline(8192)).items():
        r.record(witness, out["ready"], base64.b64decode(out["signature"], validate=True))
    lease = admit_stage(r, a.stage)
    if not lease:
        print("denied", flush=True)
        return
    guard = start_guard(lease.site, a.port, lease.deadline)
    if guard.wait() != 0:
        msg = "SOURCE_GUARD_FAILED"
        raise SystemExit(msg)


if __name__ == "__main__":
    main()
