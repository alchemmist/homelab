"""Offline owner-render contract for the www-only adapter."""

from copy import deepcopy
from typing import cast

import pytest
import yaml

from ci.quality.closed_root_owners import CATALOG, owner_render
from services.public_entry.routes.blog import compile_route
from tests.support.entry_route_view import Doc, load_balancer_of, path_of, router_of

REJECTED = "blog owner drift"


def test_owner_render_and_drift() -> None:
    """Verify owner render, plus one negative backend-port admission case.

    A second, non-served rule must not slip an unreviewed backend
    port past admission.
    """
    objects = owner_render(owner="blog")
    catalog = yaml.safe_load(CATALOG.read_text())
    fragment = compile_route(objects, catalog)
    router = router_of(fragment, "blog-www")
    assert cast("str", router["rule"]) == "Host(`www.alchemmist.xyz`) && PathPrefix(`/`)"
    assert router["tls"] == {}
    assert router["entryPoints"] == ["websecure"]
    assert router["service"] == "blog-native"
    assert load_balancer_of(fragment, "blog-native")["servers"] == [
        {"url": "http://blog.blog.svc.cluster.local:80"}
    ]
    changed = deepcopy(objects)
    config = next(o for o in changed if o["kind"] == "ConfigMap")
    cast("Doc", config["metadata"])["name"] = "blog-other"
    with pytest.raises(ValueError, match=REJECTED):
        compile_route(changed, catalog)
    changed = deepcopy(objects)
    ingress = next(o for o in changed if o["kind"] == "Ingress")
    backend = cast("Doc", path_of(ingress, 1)["backend"])
    service = cast("Doc", backend["service"])
    cast("Doc", service["port"])["number"] = 81
    with pytest.raises(ValueError, match=REJECTED):
        compile_route(changed, catalog)
    with pytest.raises(ValueError, match=REJECTED):
        compile_route(objects, {"hosts": {}})
