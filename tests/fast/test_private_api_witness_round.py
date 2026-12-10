import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools.private_api_dns.shadow import SITES
from tools.private_api_dns.witness_round import WitnessRound, statement


def test_signed_round_admission_and_replay_boundaries():
    keys = {w: Ed25519PrivateKey.generate() for w in SITES}
    pins = {w: k.public_key().public_bytes_raw() for w, k in keys.items()}
    now = [12]
    new = lambda: WitnessRound(9, pins, lambda: now[0])
    r = new()
    ready = {s: s != "home" for s in SITES}

    def sign(r, w, v):
        return keys[w].sign(statement(w, r.generation, r.nonce, v))

    for w in ("home", "nl"):
        r.record(w, ready, sign(r, w, ready))
    old = sign(r, "nl", ready)
    now[0] = 71.9
    grant = r.finish(9, (SITES["moscow"],))
    assert grant.deadline == 72 and not grant.serves(9, (SITES["moscow"],), 72)
    with pytest.raises(ValueError, match="CLOSED"):
        r.finish(9, (SITES["moscow"],))
    r = new()
    with pytest.raises(ValueError, match="UNAUTHENTICATED"):
        r.record("nl", ready, old)
    with pytest.raises(ValueError, match="UNAUTHENTICATED"):
        r.record("nl", ready, sign(r, "home", ready))
    for _ in range(2):
        r.record("nl", ready, sign(r, "nl", ready))
    assert r.finish(9, (SITES["moscow"],)) is None
    r = new()
    r.record("home", ready, sign(r, "home", ready))
    different = dict.fromkeys(SITES, True)
    with pytest.raises(ValueError, match="EQUIVOCATION"):
        r.record("home", different, sign(r, "home", different))
    with pytest.raises(ValueError, match="CLOSED"):
        r.record("nl", ready, sign(r, "nl", ready))
    r = new()
    now[0] += 60
    with pytest.raises(ValueError, match="EXPIRED"):
        r.record("home", ready, sign(r, "home", ready))
    with pytest.raises(ValueError, match="DISTINCT"):
        WitnessRound(9, dict.fromkeys(SITES, pins["home"]))
