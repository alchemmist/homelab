"""Offline owner render and fail-closed drift evidence."""

import copy

import pytest
import yaml

from ci.quality.closed_root_owners import CATALOG, owner_render
from services.public_entry.routes.wishlist import compile_route


def test_owner_render_and_drift() -> None:
    objects = owner_render(owner="wishlist")
    catalog = yaml.safe_load(CATALOG.read_text())
    result = compile_route(objects, catalog)
    router = result["http"]["routers"]["wishlist-native"]
    assert router["entryPoints"] == ["websecure"]
    assert router["tls"] == {}
    assert "PathPrefix(`/`)" in router["rule"]
    changed = copy.deepcopy(objects)
    ingress = next(o for o in changed if o["kind"] == "Ingress")
    ingress["spec"]["rules"][0]["http"]["paths"][0]["path"] = "/changed"
    with pytest.raises(ValueError):
        compile_route(changed, catalog)
    with pytest.raises(ValueError):
        compile_route([], catalog)
