"""Offline owner render and fail-closed drift evidence."""

import copy
from typing import cast

import pytest
import yaml

from ci.quality.closed_root_owners import CATALOG, WISHLIST_BACKEND_PATHS, owner_render
from services.public_entry.routes.wishlist import BACKEND, FRONTEND, compile_route
from tests.support.entry_route_view import load_balancer_of, path_of, router_of

DRIFT = "unsupported Wishlist owner objects"


def test_owner_render_and_drift() -> None:
    objects = owner_render(owner="wishlist")
    catalog = yaml.safe_load(CATALOG.read_text())
    result = compile_route(objects, catalog)
    assert set(result["http"]["routers"]) == {BACKEND, FRONTEND}
    for router in result["http"]["routers"].values():
        assert router["entryPoints"] == ["websecure"]
        assert router["tls"] == {}
        assert "Host(`wishlist.alchemmist.xyz`)" in cast("str", router["rule"])
        assert router["priority"] == len(cast("str", router["rule"]).encode())
    backend = router_of(result, BACKEND)
    frontend = router_of(result, FRONTEND)
    assert cast("str", backend["rule"]).count("PathPrefix") == len(WISHLIST_BACKEND_PATHS)
    for path in WISHLIST_BACKEND_PATHS:
        assert f"PathPrefix(`{path}`)" in cast("str", backend["rule"])
    assert "Path(`/`)" in cast("str", backend["rule"])
    assert cast("str", frontend["rule"]).endswith("PathPrefix(`/`)")
    assert backend["priority"] > frontend["priority"]
    assert backend["service"] == BACKEND
    assert frontend["service"] == FRONTEND
    assert load_balancer_of(result, BACKEND)["servers"] == [
        {"url": "http://wishlist.wishlist.svc.cluster.local:80"}
    ]
    assert load_balancer_of(result, FRONTEND)["servers"] == [
        {"url": "http://wishlist-frontend.wishlist.svc.cluster.local:80"}
    ]
    for load_balancer in (
        load_balancer_of(result, BACKEND),
        load_balancer_of(result, FRONTEND),
    ):
        assert load_balancer["passHostHeader"] is True
    changed = copy.deepcopy(objects)
    ingress = next(o for o in changed if o["kind"] == "Ingress" and o["metadata"]["name"] == "wishlist")
    path_of(ingress, 0)["path"] = "/changed"
    with pytest.raises(ValueError, match=DRIFT):
        compile_route(changed, catalog)
    frontend_removed = [
        o
        for o in copy.deepcopy(objects)
        if not (o["kind"] == "Ingress" and o["metadata"]["name"] == "wishlist-frontend")
    ]
    with pytest.raises(ValueError, match=DRIFT):
        compile_route(frontend_removed, catalog)
    with pytest.raises(ValueError, match=DRIFT):
        compile_route([], catalog)
