"""One controller-local challenge round for signed regional observations (offline pilot)."""

import secrets

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .lease_clock import boot_elapsed
from .lease import Lease
from .shadow import SITES
from .witness_statement import statement


class WitnessRound:
    """Single-owner, single-threaded; never restore a challenge from disk."""

    def __init__(self, generation, pins, clock=boot_elapsed):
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

    def discard(self):
        """Consume this nonce even when staged readback could not complete."""
        self._closed = True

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
