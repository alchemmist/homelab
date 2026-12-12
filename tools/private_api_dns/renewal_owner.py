"""In-memory renewal state for one serialized DNS writer; no socket or persisted grants."""

from typing import TYPE_CHECKING

from .lease_clock import boot_elapsed
from .leased_source import readback
from .signed_source_trial import admit_stage
from .witness_round import WitnessRound

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from .lease import Lease


class RenewalOwner:
    """In-memory renewal state; challenge nonces and at most one live lease."""

    def __init__(
        self,
        pins: "Mapping[str, bytes]",
        clock: "Callable[[], float]" = boot_elapsed,
    ) -> None:
        """Start without a live lease and without a pending challenge."""
        self._pins = dict(pins)
        self._clock = clock
        self._pending: WitnessRound | None = None
        self._latest_nonce: str | None = None
        self._generation = 0
        self._site: str | None = None
        self._lease: Lease | None = None

    def begin(self, generation: int) -> str:
        """Begin a challenge; a newer round supersedes the pending one.

        A newer challenge supersedes the pending one even for the same generation.
        """
        if type(generation) is not int or generation < self._generation:
            msg = "STALE_GENERATION"
            raise ValueError(msg)
        pending = WitnessRound(generation, self._pins, self._clock)
        self._latest_nonce = pending.nonce
        self._pending = pending
        self._generation = generation
        return pending.nonce

    def _round(self, nonce: str) -> "WitnessRound":
        if self._pending is None or self._pending.nonce != nonce:
            msg = "SUPERSEDED_CHALLENGE"
            raise ValueError(msg)
        return self._pending

    def record(self, nonce: str, witness: str, ready: "dict[str, bool]", signature: bytes) -> None:
        """Defer one signed report into the named pending round."""
        self._round(nonce).record(witness, ready, signature)

    def commit(
        self,
        nonce: str,
        stage: int,
        query: "Callable[[int, str], tuple[str, ...]]" = readback,
        *,
        validate: "Callable[[int], None] | None" = None,
    ) -> bool:
        """Commit the named challenge after its staged readback; True grants.

        A failed readback or failed quorum consumes this challenge, never the
        live lease.
        """
        r = self._round(nonce)
        self._pending = None
        grant = admit_stage(r, stage, query)
        if grant and validate is not None:
            validate(grant.generation)
            if self._clock() >= grant.deadline:
                msg = "EXPIRED_DURING_VALIDATION"
                raise ValueError(msg)
        if self._latest_nonce != nonce:
            msg = "SUPERSEDED_DURING_READBACK"
            raise ValueError(msg)
        if not grant:
            return False
        if self._lease and grant.generation == self._lease.generation and grant.site != self._site:
            msg = "GENERATION_REUSED_FOR_DIFFERENT_SITE"
            raise ValueError(msg)
        self._lease = grant
        self._site = grant.site
        return True

    def current(self) -> "Lease | None":
        """Return the live lease while it precedes its exclusive deadline."""
        lease = self._lease
        return lease if lease and self._clock() < lease.deadline else None
