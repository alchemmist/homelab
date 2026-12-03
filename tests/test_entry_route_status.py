"""Verify native status and legacy Kuma share only the reviewed policy proxy."""

from copy import deepcopy

import pytest
import yaml

from ci.quality.closed_root_backend import plain, view
from ci.quality.closed_root_owners import CATALOG
from ci.quality.closed_status_owner import owner_objects
from services.public_entry.routes.status import compile_route


def test_two_hosts_require_the_shared_policy_owner() -> None:
    objects = owner_objects()
    catalog = yaml.safe_load(CATALOG.read_text())
    http = view(compile_route(objects, catalog)["http"])
    assert http["services"] == {
        "status-policy": {
            "loadBalancer": {
                "passHostHeader": True,
                "servers": [
                    {"url": "http://public-web-kuma-proxy.uptime-kuma.svc.cluster.local:80"}
                ],
            }
        }
    }
    for host, router in [
        ("status.alchemmist.xyz", "status-closedStatus"),
        ("kuma.socrat.alchemmist.xyz", "status-closedStatusRedirect"),
    ]:
        rule = f"Host(`{host}`) && PathPrefix(`/`)"
        assert view(http["routers"])[router] == {
            "rule": rule,
            "entryPoints": ["websecure"],
            "tls": {},
            "priority": len(rule.encode()),
            "service": "status-policy",
        }
        incomplete = deepcopy(catalog)
        del incomplete["hosts"]["uptime-kuma"][host]
        with pytest.raises(ValueError, match="incomplete status policy owner"):
            compile_route(objects, incomplete)
    without_legacy = [d for d in objects if view(d["metadata"])["name"] != "kuma-admin-browser"]
    with pytest.raises(ValueError, match="incomplete status policy owner"):
        compile_route(without_legacy, catalog)
    policy = next(
        d
        for d in objects
        if d["kind"] == "ConfigMap" and view(d["metadata"])["name"] == "public-web-kuma-policy"
    )
    data = view(policy["data"])
    data["nginx.conf"] = plain(data["nginx.conf"]) + "\n# drift\n"
    with pytest.raises(ValueError, match="incomplete status policy owner"):
        compile_route(objects, catalog)
