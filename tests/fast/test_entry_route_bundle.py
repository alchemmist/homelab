"""Offline fail-closed contract for the pure file-provider route bundle composer.

Every composer guard reports one documented reason (``invalid or unresolved route
bundle``), so the module-level ``REJECTED`` match pins the reason as well as the
exception class and cannot pass on an unrelated failure. A Traefik dynamic
section entry is an arbitrarily nested YAML mapping, and the recursive ``Spec``
alias keeps every level indexable under strict mypy without ``Any``.
"""

from collections.abc import Callable
from copy import deepcopy
from typing import cast

import pytest

from services.public_entry.route_bundle import compose

REJECTED = "invalid or unresolved route bundle"

Spec = dict[str, "Spec | object"]
Http = dict[str, dict[str, Spec]]
Mutation = Callable[[Http], object]


def fragment() -> Spec:
    """Return one admitted router, service and serversTransport triple.

    The mapping is built in an annotated local rather than returned inline: a
    bare literal infers nested concrete dict types, which dict's invariance
    refuses to hand back as a recursive ``Spec``.
    """
    fragment_: Spec = {
        "http": {
            "routers": {
                "r": {
                    "rule": "Host(`example.test`)",
                    "entryPoints": ["websecure"],
                    "tls": {},
                    "service": "s@file",
                }
            },
            "services": {
                "s": {
                    "loadBalancer": {
                        "servers": [{"url": "https://backend.test"}],
                        "serversTransport": "t",
                    }
                }
            },
            "serversTransports": {"t": {"serverName": "backend.test"}},
        }
    }
    return fragment_


def http_of(fragment: object) -> Http:
    """Project a fragment's ``http`` section so drift can be written in place.

    The fragment arrives as an argument or as ``compose``'s own composed return, so
    the projection happens here once rather than at every write site.
    """
    return cast("Http", cast("Spec", fragment)["http"])


def test_preserves_and_copies() -> None:
    source = fragment()
    before = deepcopy(source)
    result = compose([source])
    assert result == before
    http_of(result)["routers"]["r"]["tls"] = {"certResolver": "external"}
    assert source == before
    assert http_of(result)["routers"]["r"]["tls"] == {"certResolver": "external"}


@pytest.mark.parametrize(
    "mutation",
    [
        lambda h: h["routers"]["r"].pop("tls"),
        lambda h: h["services"].clear(),
        lambda h: h["serversTransports"].clear(),
        lambda h: h["routers"]["r"].update(service="s@other"),
        lambda h: h.update(middlewares={}),
        lambda h: h["services"].update(s={"weighted": {"services": [{"name": "s"}]}}),
    ],
    ids=[
        "tls-pin-removed",
        "backend-service-removed",
        "transport-removed",
        "foreign-provider",
        "unapproved-middleware-section",
        "service-hidden-behind-weighted-wrapper",
    ],
)
def test_rejects_incomplete_graph(mutation: Mutation) -> None:
    """Refuse a graph whose TLS pin, service, transport or provider link is broken."""
    source = fragment()
    mutation(http_of(source))
    with pytest.raises(ValueError, match=REJECTED):
        compose([source])


def test_duplicate_even_identical() -> None:
    with pytest.raises(ValueError, match=REJECTED):
        compose([fragment(), fragment()])


@pytest.mark.parametrize(
    "references",
    [["auth@file"], ["auth@docker"], [], None, ""],
)
def test_unapproved_router_middleware_never_disappears(references: object) -> None:
    """Refuse middleware a router must never silently carry.

    A named reference to any provider, and any empty or non-list value, is
    rejected rather than dropped.
    """
    source = fragment()
    http_of(source)["routers"]["r"]["middlewares"] = references
    with pytest.raises(ValueError, match=REJECTED):
        compose([source])


@pytest.mark.parametrize(
    ("mode", "spec"),
    [("weighted", {"services": [{"name": "s"}]}), ("mirroring", {"service": "s"})],
)
def test_transport_only_belongs_to_upstream_load_balancer(mode: str, spec: Spec) -> None:
    source = fragment()
    http = http_of(source)
    http["routers"]["r"]["service"] = "parent"
    http["services"]["parent"] = {mode: spec}
    assert compose([source]) == source
    spec["serversTransport"] = "t"
    with pytest.raises(ValueError, match=REJECTED):
        compose([source])


@pytest.mark.parametrize(
    "fragments",
    [
        [],
        [{"http": {}}],
        [fragment(), {"http": {"routers": {}}}],
        [{"http": {"routers": None}}],
    ],
    ids=[
        "no-owner-at-all",
        "owner-with-empty-section",
        "admitted-owner-plus-router-less-owner",
        "routers-section-without-mapping",
    ],
)
def test_empty_owner_is_not_a_successful_bundle(fragments: list[Spec]) -> None:
    """Refuse an absent owner, an empty section, a router-less shadow and non-mapping routers."""
    with pytest.raises(ValueError, match=REJECTED):
        compose(list(fragments))
