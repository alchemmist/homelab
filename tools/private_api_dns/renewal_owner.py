"""In-memory renewal state for one serialized DNS writer; no socket or persisted grants."""

from .lease_clock import boot_elapsed
from .signed_source_trial import admit_stage
from .leased_source import readback
from .witness_round import WitnessRound


class RenewalOwner:
    def __init__(self, pins, clock=boot_elapsed):
        self._pins = dict(pins)
        self._clock = clock
        self._pending = None
        self._latest_nonce = None
        self._generation = 0
        self._site = None
        self._lease = None

    def begin(self, generation):
        if type(generation) is not int or generation < self._generation:
            raise ValueError("STALE_GENERATION")
        pending = WitnessRound(generation, self._pins, self._clock)
        # A newer challenge supersedes the pending one even for the same generation.
        self._latest_nonce = pending.nonce
        self._pending = pending
        self._generation = generation
        return pending.nonce

    def _round(self, nonce):
        if self._pending is None or self._pending.nonce != nonce:
            raise ValueError("SUPERSEDED_CHALLENGE")
        return self._pending

    def record(self, nonce, witness, ready, signature):
        self._round(nonce).record(witness, ready, signature)

    def commit(self, nonce, stage, query=readback, *, validate=None):
        r = self._round(nonce)
        self._pending = None
        # Failed readback and failed quorum consume this challenge, not the live lease.
        grant = admit_stage(r, stage, query)
        if grant and validate is not None:
            validate(grant.generation)
            if self._clock() >= grant.deadline:
                raise ValueError("EXPIRED_DURING_VALIDATION")
        if self._latest_nonce != nonce:
            raise ValueError("SUPERSEDED_DURING_READBACK")
        if not grant:
            return False
        if (
            self._lease
            and grant.generation == self._lease.generation
            and grant.site != self._site
        ):
            raise ValueError("GENERATION_REUSED_FOR_DIFFERENT_SITE")
        self._lease = grant
        self._site = grant.site
        return True

    def current(self):
        lease = self._lease
        return lease if lease and self._clock() < lease.deadline else None
