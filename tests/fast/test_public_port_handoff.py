"""Offline exact-port acceptance, partial-bind rejection and rollback fencing."""

import pytest

from ci.quality.public_port_handoff import PORTS, require_owner


def snapshot(owner):
    return {key: frozenset() if owner is None else frozenset({owner}) for key in PORTS}


def test_transfer_and_rollback():
    for owner in ("transit", None, "traefik", None, "transit"):
        require_owner(snapshot(owner), owner)


@pytest.mark.parametrize("key", sorted(PORTS))
def test_partial_bind_and_competing_rollback_owner(key):
    partial = snapshot("traefik")
    partial[key] = frozenset()
    with pytest.raises(ValueError):
        require_owner(partial, "traefik")
    competing = snapshot(None)
    competing[key] = frozenset({"traefik"})
    with pytest.raises(ValueError):
        require_owner(competing, None)
    competing = snapshot("transit")
    competing[key] = frozenset({"transit", "traefik"})
    with pytest.raises(ValueError):
        require_owner(competing, "transit")


@pytest.mark.parametrize("key", sorted(PORTS))
def test_missing_observation_is_not_free(key):
    evidence = snapshot(None)
    del evidence[key]
    with pytest.raises(ValueError, match="Incomplete"):
        require_owner(evidence, None)


def test_tcp_and_udp_443_are_independent():
    evidence = snapshot(None)
    evidence[("udp", 443)] = frozenset({"unknown"})
    with pytest.raises(ValueError):
        require_owner(evidence, None)


@pytest.mark.parametrize("owner", ["", " transit", "transit ", 1, False])
def test_invalid_identities(owner):
    with pytest.raises(ValueError):
        require_owner(snapshot(None), owner)


@pytest.mark.parametrize("key", [("TCP", 80), ("tcp", 80.0), ("udp", True), ("tcp", 0)])
def test_invalid_extra_tuple(key):
    evidence = snapshot(None)
    evidence.pop(key, None)
    evidence[key] = frozenset()
    with pytest.raises(ValueError):
        require_owner(evidence, None)


def test_duplicate_owner_rows_are_not_accepted_as_sets():
    evidence = snapshot("transit")
    evidence[("tcp", 80)] = ["transit", "transit"]
    with pytest.raises(ValueError):
        require_owner(evidence, "transit")


def test_phase_order_and_retry():
    from ci.quality.public_port_handoff import Handoff

    handoff = Handoff("transit", "traefik")
    with pytest.raises(ValueError):
        handoff.observe(snapshot("traefik"), "traefik")
    for owner in ("transit", None, "traefik", None, "transit"):
        handoff.observe(snapshot(owner), owner)
    with pytest.raises(ValueError):
        handoff.observe(snapshot("transit"), "transit")
