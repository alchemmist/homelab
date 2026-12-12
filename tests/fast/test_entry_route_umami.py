"""Exercise the offline adapter with actual Umami owner manifests."""

from copy import deepcopy
from typing import cast

import pytest
import yaml

from ci.quality.closed_root_owners import CATALOG, owner_render
from services.public_entry.routes.umami import compile_route
from tests.support.entry_route_view import Doc, container_of, load_balancer_of, path_of, router_of


def test_native_route_requires_reviewed_host_and_workload() -> None:
    objects = owner_render(owner="umami")
    catalog = yaml.safe_load(CATALOG.read_text())
    result = compile_route(objects, catalog)
    rule = "Host(`umami.alchemmist.xyz`) && PathPrefix(`/`)"
    assert router_of(result, "umami-root") == {
        "entryPoints": ["websecure"],
        "tls": {},
        "rule": rule,
        "priority": len(rule.encode()),
        "service": "umami-native",
    }
    assert load_balancer_of(result, "umami-native") == {
        "passHostHeader": True,
        "servers": [{"url": "http://umami.umami.svc.cluster.local:80"}],
    }
    with pytest.raises(ValueError, match="unsupported Umami owner render"):
        compile_route(objects, {"hosts": {}})
    changed = deepcopy(objects)
    container = container_of(next(d for d in changed if d["kind"] == "Deployment"))
    env_from = cast("list[Doc]", container["envFrom"])
    cast("Doc", env_from[0]["secretRef"])["name"] = "other"
    with pytest.raises(ValueError, match="unreviewed Umami workload"):
        compile_route(changed, catalog)
    path_of(next(d for d in objects if d["kind"] == "Ingress"), 0)["path"] = "/script.js"
    with pytest.raises(ValueError, match="unsupported Umami owner"):
        compile_route(objects, catalog)
