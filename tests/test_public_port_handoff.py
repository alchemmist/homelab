"""Offline exact-port acceptance, partial-bind rejection and rollback fencing."""

from typing import cast

import pytest

from ci.quality.public_port_handoff import PORTS, require_owner


def snapshot(owner: str | None) -> dict[tuple[str, int], frozenset[str]]:
    return {key: frozenset() if owner is None else frozenset({owner}) for key in PORTS}


def test_transfer_and_rollback() -> None:
    for owner in ("transit", None, "traefik", None, "transit"):
        require_owner(snapshot(owner), owner)


@pytest.mark.parametrize("key", sorted(PORTS))
def test_partial_bind_and_competing_rollback_owner(key: tuple[str, int]) -> None:
    partial = snapshot("traefik")
    partial[key] = frozenset()
    with pytest.raises(ValueError, match="exclusive and complete"):
        require_owner(partial, "traefik")
    competing = snapshot(None)
    competing[key] = frozenset({"traefik"})
    with pytest.raises(ValueError, match="exclusive and complete"):
        require_owner(competing, None)
    competing = snapshot("transit")
    competing[key] = frozenset({"transit", "traefik"})
    with pytest.raises(ValueError, match="exclusive and complete"):
        require_owner(competing, "transit")


@pytest.mark.parametrize("key", sorted(PORTS))
def test_missing_observation_is_not_free(key: tuple[str, int]) -> None:
    evidence = snapshot(None)
    del evidence[key]
    with pytest.raises(ValueError, match="Incomplete"):
        require_owner(evidence, None)


def test_tcp_and_udp_443_are_independent() -> None:
    evidence = snapshot(None)
    evidence[("udp", 443)] = frozenset({"unknown"})
    with pytest.raises(ValueError, match="exclusive and complete"):
        require_owner(evidence, None)


@pytest.mark.parametrize("owner", ["", " transit", "transit ", 1, False])
def test_invalid_identities(owner: object) -> None:
    with pytest.raises(ValueError, match="Invalid owner identity"):
        require_owner(snapshot(None), cast("str | None", owner))


@pytest.mark.parametrize("key", [("TCP", 80), ("tcp", 80.0), ("udp", True), ("tcp", 0)])
def test_invalid_extra_tuple(key: object) -> None:
    evidence: dict[object, object] = dict(snapshot(None))
    evidence.pop(key, None)
    evidence[key] = frozenset()
    # An invalid extra socket tuple must be rejected even on otherwise-good rows.
    with pytest.raises(ValueError, match="Invalid socket tuple"):
        require_owner(cast("dict[tuple[str, int], frozenset[str]]", evidence), None)


def test_duplicate_owner_rows_are_not_accepted_as_sets() -> None:
    evidence: dict[object, object] = dict(snapshot("transit"))
    evidence[("tcp", 80)] = ["transit", "transit"]
    with pytest.raises(ValueError, match="Invalid owner evidence"):
        require_owner(cast("dict[tuple[str, int], frozenset[str]]", evidence), "transit")


def test_phase_order_and_retry() -> None:
    from ci.quality.public_port_handoff import Handoff

    handoff = Handoff("transit", "traefik")
    with pytest.raises(ValueError, match="Out-of-order"):
        handoff.observe(snapshot("traefik"), "traefik")
    for owner in ("transit", None, "traefik", None, "transit"):
        handoff.observe(snapshot(owner), owner)
    with pytest.raises(ValueError, match="Out-of-order"):
        handoff.observe(snapshot("transit"), "transit")
