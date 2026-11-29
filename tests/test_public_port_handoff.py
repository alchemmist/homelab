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
