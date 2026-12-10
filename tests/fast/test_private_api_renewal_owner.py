import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools.private_api_dns.renewal_owner import RenewalOwner
from tools.private_api_dns.shadow import SITES
from tools.private_api_dns.witness_statement import statement


def test_renewal_supersession_and_handoff():
    keys = {w: Ed25519PrivateKey.generate() for w in SITES}
    now = [0.0]
    pins = {w: k.public_key().public_bytes_raw() for w, k in keys.items()}
    owner = RenewalOwner(pins, lambda: now[0])

    def begin(g, site, peers=("home", "moscow")):
        nonce = owner.begin(g)
        ready = {s: s == site for s in SITES}
        for w in peers:
            owner.record(nonce, w, ready, keys[w].sign(statement(w, g, nonce, ready)))
        return nonce

    def read(g, site):
        return lambda _, typ: (f'"{g}"',) if typ == "TXT" else (SITES[site],)

    assert owner.commit(begin(83, "home"), 0, read(83, "home"))
    old = owner.current()
    now[0] = 45
    late = begin(83, "home")
    latest = begin(83, "home")
    assert owner.current() == old
    with pytest.raises(ValueError, match="SUPERSEDED"):
        owner.commit(late, 0, read(83, "home"))
    assert owner.commit(latest, 0, read(83, "home"))
    now[0] = 60
    assert owner.current().deadline == 105
    with pytest.raises(ValueError, match="REUSED"):
        owner.commit(begin(83, "moscow"), 0, read(83, "moscow"))
    assert owner.current().site == "home"
    lost = begin(84, "moscow", ("nl",))
    assert not owner.commit(lost, 0, read(84, "moscow"))
    assert owner.current().deadline == 105
    with pytest.raises(ValueError, match="STALE"):
        owner.begin(83)
    now[0] = 105
    assert owner.current() is None
    assert owner.commit(begin(84, "moscow"), 0, read(84, "moscow"))
    assert owner.current().site == "moscow"
    assert RenewalOwner(pins, lambda: now[0]).current() is None
