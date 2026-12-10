"""Canonical signed witness message shared by the host and controller."""

import json
import re

from .shadow import NAME, SITES


def statement(witness: str, generation: int, nonce: str, ready: "dict[str, bool]") -> bytes:
    """Build the canonical signed witness message; refuse malformed reports."""
    if (
        type(generation) is not int
        or generation < 1
        or not re.fullmatch("[0-9a-f]{64}", nonce)
        or witness not in SITES
        or type(ready) is not dict
        or set(ready) != set(SITES)
        or not all(type(v) is bool for v in ready.values())
    ):
        msg = "INVALID_WITNESS_REPORT"
        raise ValueError(msg)
    return json.dumps(
        {
            "purpose": "socrat-private-api-witness/v1",
            "authority": NAME,
            "port": 16443,
            "candidates": SITES,
            "witness": witness,
            "generation": generation,
            "nonce": nonce,
            "ready": ready,
        },
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()
