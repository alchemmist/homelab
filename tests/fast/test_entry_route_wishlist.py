"""Offline owner render and fail-closed drift evidence."""

import copy
from typing import cast

import pytest
import yaml

from ci.quality.closed_root_owners import CATALOG, owner_render
from services.public_entry.routes.wishlist import compile_route
from tests.support.entry_route_view import load_balancer_of, path_of, router_of

DRIFT = "unsupported Wishlist owner objects"


def test_owner_render_and_drift() -> None:
    objects = owner_render(owner="wishlist")
    catalog = yaml.safe_load(CATALOG.read_text())
    result = compile_route(objects, catalog)
    router = router_of(result, "wishlist-native")
    assert router["entryPoints"] == ["websecure"]
    assert router["tls"] == {}
    assert "Path(`/`)" in cast("str", router["rule"])
    front = router_of(result, "wishlist-frontend")
    assert "PathPrefix(`/`)" in cast("str", front["rule"])
    assert front["service"] == "wishlist-frontend"
    assert load_balancer_of(result, "wishlist-frontend")["servers"] == [
        {"url": "http://wishlist-frontend.wishlist.svc.cluster.local:80"}
    ]
    assert router["service"] == "wishlist-native"
    load_balancer = load_balancer_of(result, "wishlist-native")
    assert load_balancer["servers"] == [{"url": "http://wishlist.wishlist.svc.cluster.local:80"}]
    assert load_balancer["passHostHeader"] is True
    for index, obj in enumerate(objects):
        if obj["kind"] != "Ingress":
            continue
        changed = copy.deepcopy(objects)
        path_of(changed[index], 0)["path"] = "/changed"
        with pytest.raises(ValueError, match=DRIFT):
            compile_route(changed, catalog)
    with pytest.raises(ValueError, match=DRIFT):
        compile_route([], catalog)
