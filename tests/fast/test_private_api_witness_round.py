"""Witness-round admission and replay boundaries for the signed regional stage."""

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools.private_api_dns.shadow import SITES
from tools.private_api_dns.witness_round import WitnessRound
from tools.private_api_dns.witness_statement import statement

GENERATION = 9
OPEN_CLOCK = 12
CLOSED_CLOCK = 71.9
GRANT_DEADLINE = 72
SERVES_WINDOW = 72
EXPIRY_STEP = 60


def test_signed_round_admission_and_replay_boundaries() -> None:
    """Signed rounds bind admission, replay and equivocation to the reviewed window."""
    keys = {w: Ed25519PrivateKey.generate() for w in SITES}
    pins = {w: k.public_key().public_bytes_raw() for w, k in keys.items()}
    now = [float(OPEN_CLOCK)]

    def new() -> WitnessRound:
        return WitnessRound(GENERATION, pins, lambda: now[0])

    r = new()
    ready = {s: s != "home" for s in SITES}

    def sign(round_: WitnessRound, witness: str, votes: "dict[str, bool]") -> bytes:
        return keys[witness].sign(statement(witness, round_.generation, round_.nonce, votes))

    for w in ("home", "nl"):
        r.record(w, ready, sign(r, w, ready))
    old = sign(r, "nl", ready)
    now[0] = CLOSED_CLOCK
    grant = r.finish(GENERATION, (SITES["moscow"],))
    assert grant is not None
    assert grant.deadline == GRANT_DEADLINE
    assert grant.serves(GENERATION, (SITES["moscow"],), SERVES_WINDOW) is False
    with pytest.raises(ValueError, match="CLOSED"):
        r.finish(GENERATION, (SITES["moscow"],))
    r = new()
    with pytest.raises(ValueError, match="UNAUTHENTICATED"):
        r.record("nl", ready, old)
    with pytest.raises(ValueError, match="UNAUTHENTICATED"):
        r.record("nl", ready, sign(r, "home", ready))
    for _ in range(2):
        r.record("nl", ready, sign(r, "nl", ready))
    assert r.finish(GENERATION, (SITES["moscow"],)) is None
    r = new()
    r.record("home", ready, sign(r, "home", ready))
    different = dict.fromkeys(SITES, True)
    with pytest.raises(ValueError, match="EQUIVOCATION"):
        r.record("home", different, sign(r, "home", different))
    with pytest.raises(ValueError, match="CLOSED"):
        r.record("nl", ready, sign(r, "nl", ready))
    r = new()
    now[0] += EXPIRY_STEP
    with pytest.raises(ValueError, match="EXPIRED"):
        r.record("home", ready, sign(r, "home", ready))
    with pytest.raises(ValueError, match="DISTINCT"):
        WitnessRound(GENERATION, dict.fromkeys(SITES, pins["home"]))
