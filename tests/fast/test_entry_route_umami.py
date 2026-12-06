"""Exercise the offline adapter with actual Umami owner manifests."""

from copy import deepcopy

import pytest
import yaml

from ci.quality.closed_root_owners import CATALOG, owner_render
from services.public_entry.routes.umami import compile_route


def test_native_route_requires_reviewed_host_and_workload() -> None:
    objects = owner_render(owner="umami")
    catalog = yaml.safe_load(CATALOG.read_text())
    http = compile_route(objects, catalog)["http"]
    rule = "Host(`umami.alchemmist.xyz`) && PathPrefix(`/`)"
    assert http["routers"] == {
        "umami-root": {
            "entryPoints": ["websecure"],
            "tls": {},
            "rule": rule,
            "priority": len(rule.encode()),
            "service": "umami-native",
        }
    }
    assert http["services"]["umami-native"]["loadBalancer"] == {
        "passHostHeader": True,
        "servers": [{"url": "http://umami.umami.svc.cluster.local:80"}],
    }
    with pytest.raises(ValueError, match="unsupported Umami owner render"):
        compile_route(objects, {"hosts": {}})
    changed = deepcopy(objects)
    container = next(d for d in changed if d["kind"] == "Deployment")["spec"]["template"]["spec"][
        "containers"
    ][0]
    container["envFrom"][0]["secretRef"]["name"] = "other"
    with pytest.raises(ValueError, match="unreviewed Umami workload"):
        compile_route(changed, catalog)
    next(d for d in objects if d["kind"] == "Ingress")["spec"]["rules"][0]["http"]["paths"][0][
        "path"
    ] = "/script.js"
    with pytest.raises(ValueError, match="unsupported Umami owner"):
        compile_route(objects, catalog)
