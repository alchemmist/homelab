"""One controller-local challenge round for signed regional observations (offline pilot)."""

import json
import secrets
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .lease import Lease
from .shadow import NAME, SITES


def statement(witness, generation, nonce, ready):
    if (
        witness not in SITES
        or type(ready) is not dict
        or set(ready) != set(SITES)
        or not all(type(v) is bool for v in ready.values())
    ):
        raise ValueError("INVALID_WITNESS_REPORT")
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


class WitnessRound:
    """Single-owner, single-threaded; never restore a challenge from disk."""

    def __init__(self, generation, pins, clock=time.monotonic):
        if type(generation) is not int or generation < 1:
            raise ValueError("INVALID_GENERATION")
        if (
            set(pins) != set(SITES)
            or not all(type(v) is bytes for v in pins.values())
            or len(set(pins.values())) != len(SITES)
        ):
            raise ValueError("DISTINCT_WITNESS_PINS_REQUIRED")
        self._keys = {w: Ed25519PublicKey.from_public_bytes(k) for w, k in pins.items()}
        self.generation = generation
        self.nonce = secrets.token_hex(32)
        self._clock = clock
        self._start = clock()
        self._votes = {}
        self._closed = False

    def _open(self):
        if self._closed or not 0 <= self._clock() - self._start < 60:
            raise ValueError("ROUND_CLOSED_OR_EXPIRED")

    def record(self, witness, ready, signature):
        self._open()
        data = statement(witness, self.generation, self.nonce, ready)
        try:
            self._keys[witness].verify(signature, data)
        except InvalidSignature:
            raise ValueError("UNAUTHENTICATED_REPORT") from None
        if witness in self._votes:
            if self._votes[witness] != ready:
                self._closed = True
                raise ValueError("WITNESS_EQUIVOCATION")
            return
        self._votes[witness] = ready.copy()

    def finish(self, staged_generation, answers):
        self._open()
        self._closed = True
        site = next(
            (s for s in SITES if sum(r[s] for r in self._votes.values()) >= 2), None
        )
        if (
            site is None
            or type(staged_generation) is not int
            or staged_generation != self.generation
            or answers != (SITES[site],)
        ):
            return None
        return Lease(self.generation, site, self._start + 60)
