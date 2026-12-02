from copy import deepcopy

import pytest

from services.public_entry.route_bundle import compose


def fragment():
    return {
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


def test_preserves_and_copies() -> None:
    source = fragment()
    before = deepcopy(source)
    result = compose([source])
    assert result == before
    result["http"]["routers"]["r"]["tls"]["x"] = True
    assert source == before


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
)
def test_rejects_incomplete_graph(mutation):
    source = fragment()
    mutation(source["http"])
    with pytest.raises(ValueError):
        compose([source])


def test_duplicate_even_identical() -> None:
    with pytest.raises(ValueError):
        compose([fragment(), fragment()])


@pytest.mark.parametrize("references", [["auth@file"], ["auth@docker"], [], None, ""])
def test_unapproved_router_middleware_never_disappears(references):
    source = fragment()
    source["http"]["routers"]["r"]["middlewares"] = references
    with pytest.raises(ValueError):
        compose([source])


@pytest.mark.parametrize(
    "mode,spec",
    [("weighted", {"services": [{"name": "s"}]}), ("mirroring", {"service": "s"})],
)
def test_transport_only_belongs_to_upstream_load_balancer(mode, spec):
    source = fragment()
    source["http"]["routers"]["r"]["service"] = "parent"
    source["http"]["services"]["parent"] = {mode: spec}
    assert compose([source]) == source
    spec["serversTransport"] = "t"
    with pytest.raises(ValueError):
        compose([source])


@pytest.mark.parametrize("fragments", [[], [{"http": {}}], [fragment(), {"http": {"routers": {}}}]])
def test_empty_owner_is_not_a_successful_bundle(fragments):
    with pytest.raises(ValueError):
        compose(fragments)
