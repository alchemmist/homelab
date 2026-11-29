"""Offline owner-render contract for the www-only adapter."""

from copy import deepcopy

import pytest
import yaml

from ci.quality.closed_root_owners import CATALOG, owner_render
from services.public_entry.routes.blog import compile_route


def test_owner_render_and_drift():
    objects = owner_render(owner="blog")
    catalog = yaml.safe_load(CATALOG.read_text())
    fragment = compile_route(objects, catalog)
    router = fragment["http"]["routers"]["blog-www"]
    assert router["rule"] == "Host(`www.alchemmist.xyz`) && PathPrefix(`/`)"
    assert router["tls"] == {}
    assert router["entryPoints"] == ["websecure"]
    assert fragment["http"]["services"]["blog-native"]["loadBalancer"]["servers"] == [
        {"url": "http://blog.blog.svc.cluster.local:80"}
    ]
    changed = deepcopy(objects)
    ingress = next(o for o in changed if o["kind"] == "Ingress")
    ingress["spec"]["rules"][1]["http"]["paths"][0]["backend"]["service"]["port"][
        "number"
    ] = 81
    with pytest.raises(ValueError):
        compile_route(changed, catalog)
    with pytest.raises(ValueError):
        compile_route(objects, {"hosts": {}})
