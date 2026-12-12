"""One controller-local challenge round for signed regional observations (offline pilot)."""

import secrets
from typing import TYPE_CHECKING

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .lease import Lease
from .lease_clock import boot_elapsed
from .shadow import SITES
from .witness_statement import statement

ROUND_SECONDS = 60
WITNESS_QUORUM = 2

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping


class WitnessRound:
    """Single-owner, single-threaded; never restore a challenge from disk."""

    def __init__(
        self,
        generation: int,
        pins: "Mapping[str, bytes]",
        clock: "Callable[[], float]" = boot_elapsed,
    ) -> None:
        """Build a fresh round with distinct witness pins and a fresh nonce."""
        if type(generation) is not int or generation < 1:
            msg = "INVALID_GENERATION"
            raise ValueError(msg)
        if (
            set(pins) != set(SITES)
            or not all(type(v) is bytes for v in pins.values())
            or len(set(pins.values())) != len(SITES)
        ):
            msg = "DISTINCT_WITNESS_PINS_REQUIRED"
            raise ValueError(msg)
        self._keys = {w: Ed25519PublicKey.from_public_bytes(k) for w, k in pins.items()}
        self.generation = generation
        self.nonce = secrets.token_hex(32)
        self._clock = clock
        self._start = clock()
        self._votes: dict[str, dict[str, bool]] = {}
        self._closed = False

    def _open(self) -> None:
        """Refuse once closed or once the sixty-second challenge window elapsed."""
        if self._closed or not 0 <= self._clock() - self._start < ROUND_SECONDS:
            msg = "ROUND_CLOSED_OR_EXPIRED"
            raise ValueError(msg)

    def record(self, witness: str, ready: "dict[str, bool]", signature: bytes) -> None:
        """Record one signed readiness report; contradictions close the round."""
        self._open()
        data = statement(witness, self.generation, self.nonce, ready)
        try:
            self._keys[witness].verify(signature, data)
        except InvalidSignature:
            msg = "UNAUTHENTICATED_REPORT"
            raise ValueError(msg) from None
        if witness in self._votes:
            if self._votes[witness] != ready:
                self._closed = True
                msg = "WITNESS_EQUIVOCATION"
                raise ValueError(msg)
            return
        self._votes[witness] = ready.copy()

    def discard(self) -> None:
        """Consume this nonce even when staged readback could not complete."""
        self._closed = True

    def finish(self, staged_generation: int, answers: "tuple[str, ...]") -> "Lease | None":
        """Finish the round; grant a lease only for the stage's own answers."""
        self._open()
        self._closed = True
        site = next(
            (s for s in SITES if sum(r[s] for r in self._votes.values()) >= WITNESS_QUORUM), None
        )
        if (
            site is None
            or type(staged_generation) is not int
            or staged_generation != self.generation
            or answers != (SITES[site],)
        ):
            return None
        return Lease(self.generation, site, self._start + ROUND_SECONDS)
