"""Renewal owner supersession, handoff and readback interrupt semantics."""

from typing import TYPE_CHECKING

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools.private_api_dns.renewal_owner import RenewalOwner
from tools.private_api_dns.shadow import SITES
from tools.private_api_dns.witness_statement import statement

if TYPE_CHECKING:
    from collections.abc import Callable

HANDOFF_DEADLINE = 105


def test_renewal_supersession_and_handoff() -> None:
    keys = {w: Ed25519PrivateKey.generate() for w in SITES}
    now = [0.0]
    pins = {w: k.public_key().public_bytes_raw() for w, k in keys.items()}
    owner = RenewalOwner(pins, lambda: now[0])

    def begin(g: int, site: str, peers: "tuple[str, ...]" = ("home", "moscow")) -> str:
        nonce = owner.begin(g)
        ready = {s: s == site for s in SITES}
        for w in peers:
            owner.record(nonce, w, ready, keys[w].sign(statement(w, g, nonce, ready)))
        return nonce

    def read(g: int, site: str) -> "Callable[[object, str], tuple[str, ...]]":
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
    renewed_handoff = owner.current()
    assert renewed_handoff is not None
    assert renewed_handoff.deadline == HANDOFF_DEADLINE
    with pytest.raises(ValueError, match="REUSED"):
        owner.commit(begin(83, "moscow"), 0, read(83, "moscow"))
    renewed_home = owner.current()
    assert renewed_home is not None
    assert renewed_home.site == "home"
    lost = begin(84, "moscow", ("nl",))
    assert not owner.commit(lost, 0, read(84, "moscow"))
    current_after_loss = owner.current()
    assert current_after_loss is not None
    assert current_after_loss.deadline == HANDOFF_DEADLINE
    with pytest.raises(ValueError, match="STALE"):
        owner.begin(83)
    now[0] = 105
    assert owner.current() is None
    assert owner.commit(begin(84, "moscow"), 0, read(84, "moscow"))
    renewed = owner.current()
    assert renewed is not None
    assert renewed.site == "moscow"
    assert RenewalOwner(pins, lambda: now[0]).current() is None


@pytest.mark.parametrize("complete_successor", [False, True])
@pytest.mark.parametrize("successor_generation", [83, 84])
def test_supersession_inside_stage_readback(
    *, complete_successor: bool, successor_generation: int
) -> None:
    keys = {w: Ed25519PrivateKey.generate() for w in SITES}
    pins = {w: k.public_key().public_bytes_raw() for w, k in keys.items()}
    owner = RenewalOwner(pins, lambda: 10)

    def signed(generation: int, site: str) -> str:
        nonce = owner.begin(generation)
        ready = {s: s == site for s in SITES}
        for w in ("home", "moscow"):
            owner.record(nonce, w, ready, keys[w].sign(statement(w, generation, nonce, ready)))
        return nonce

    def successor_read(_: object, kind: str) -> "tuple[str, ...]":
        return (f'"{successor_generation}"',) if kind == "TXT" else (SITES["moscow"],)

    late = signed(83, "home")
    successor: list[str] = []

    def interrupted(_: object, kind: str) -> "tuple[str, ...]":
        if kind == "A":
            successor.append(signed(successor_generation, "moscow"))
            if complete_successor:
                assert owner.commit(successor[0], 0, successor_read)
            return (SITES["home"],)
        return ('"83"',)

    with pytest.raises(ValueError, match="SUPERSEDED_DURING_READBACK"):
        owner.commit(late, 0, interrupted)
    if not complete_successor:
        assert owner.current() is None
        assert owner.commit(successor[0], 0, successor_read)
    final = owner.current()
    assert final is not None
    assert final.site == "moscow"
    assert final.generation == successor_generation


def test_default_round_and_renewal_age_over_simulated_suspend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Renewal and round age default to the suspend-aware boot clock."""
    from tools.private_api_dns import lease_clock
    from tools.private_api_dns.witness_round import WitnessRound

    keys = {w: Ed25519PrivateKey.generate() for w in SITES}
    pins = {w: k.public_key().public_bytes_raw() for w, k in keys.items()}
    now = [100.0]
    monkeypatch.setattr(lease_clock.time, "CLOCK_BOOTTIME", 777, raising=False)

    def elapsed(clock: object) -> float:
        assert clock == 777
        return now[0]

    monkeypatch.setattr(lease_clock.time, "clock_gettime", elapsed)
    pending = WitnessRound(1, pins)
    owner = RenewalOwner(pins)
    nonce = owner.begin(1)
    ready = {s: s == "home" for s in SITES}
    for w in ("home", "moscow"):
        owner.record(nonce, w, ready, keys[w].sign(statement(w, 1, nonce, ready)))
    assert owner.commit(
        nonce, 0, lambda _, kind: ('"1"',) if kind == "TXT" else (SITES["home"],)
    )
    now[0] += 60
    assert owner.current() is None
    with pytest.raises(ValueError, match="CLOSED_OR_EXPIRED"):
        pending.finish(1, (SITES["home"],))
    monkeypatch.delattr(lease_clock.time, "CLOCK_BOOTTIME")
    with pytest.raises(RuntimeError, match="SUSPEND_AWARE_CLOCK_REQUIRED"):
        owner.begin(2)

    keys = {w: Ed25519PrivateKey.generate() for w in SITES}
    pins = {w: k.public_key().public_bytes_raw() for w, k in keys.items()}
    now = [100.0]
    monkeypatch.setattr(lease_clock.time, "CLOCK_BOOTTIME", 777, raising=False)

    def elapsed(clock):
        assert clock == 777
        return now[0]

    monkeypatch.setattr(lease_clock.time, "clock_gettime", elapsed)
    pending = WitnessRound(1, pins)
    owner = RenewalOwner(pins)
    nonce = owner.begin(1)
    ready = {s: s == "home" for s in SITES}
    for w in ("home", "moscow"):
        owner.record(nonce, w, ready, keys[w].sign(statement(w, 1, nonce, ready)))
    assert owner.commit(
        nonce, 0, lambda _, kind: ('"1"',) if kind == "TXT" else (SITES["home"],)
    )
    now[0] += 60
    assert owner.current() is None
    with pytest.raises(ValueError, match="CLOSED_OR_EXPIRED"):
        pending.finish(1, (SITES["home"],))
    monkeypatch.delattr(lease_clock.time, "CLOCK_BOOTTIME")
    with pytest.raises(RuntimeError, match="SUSPEND_AWARE_CLOCK_REQUIRED"):
        owner.begin(2)
