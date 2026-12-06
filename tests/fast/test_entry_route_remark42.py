"""Check native Remark42 ownership and isolation from the VPN sidecar."""

from copy import deepcopy

import pytest
import yaml

from ci.quality.closed_root_backend import entries, plain, view
from ci.quality.closed_root_owners import CATALOG, owner_render
from services.public_entry.routes.remark42 import compile_route


def test_remark42_uses_app_service_and_rejects_sidecar_or_ownership_drift() -> None:
    rows = owner_render(owner="remark42")
    catalog = yaml.safe_load(CATALOG.read_text())
    http = compile_route(rows, catalog)["http"]
    rule = "Host(`remark42.alchemmist.xyz`) && PathPrefix(`/`)"
    assert http == {
        "routers": {
            "remark42-root": {
                "entryPoints": ["websecure"],
                "rule": rule,
                "priority": len(rule.encode()),
                "tls": {},
                "service": "remark42-native",
            }
        },
        "services": {
            "remark42-native": {
                "loadBalancer": {
                    "passHostHeader": True,
                    "servers": [{"url": "http://remark42.remark42.svc.cluster.local:80"}],
                }
            }
        },
    }
    for kind in (
        "Service",
        "Deployment",
        "ConfigMap",
        "Secret",
        "PersistentVolumeClaim",
    ):
        changed = deepcopy(rows)
        obj = next(r for r in changed if r["kind"] == kind)
        if kind == "Service":
            view(entries(view(obj["spec"])["ports"])[0])["targetPort"] = "vpn"
        elif kind == "Deployment":
            pod = view(view(view(obj["spec"])["template"])["spec"])
            containers = {plain(view(c)["name"]): view(c) for c in entries(pod["containers"])}
            containers["service-vpn"]["ports"] = containers["remark42"].pop("ports")
        elif kind == "ConfigMap":
            view(obj["metadata"])["deletionTimestamp"] = "2026-01-01T00:00:00Z"
        else:
            view(obj["metadata"])["namespace"] = "foreign"
        with pytest.raises(ValueError, match=r"^unsupported Remark42 owner render$"):
            compile_route(changed, catalog)


def test_only_named_release_secret_can_inherit_the_validated_destination() -> None:
    rows = owner_render(owner="remark42")
    catalog = yaml.safe_load(CATALOG.read_text())
    secret = next(o for o in rows if o["kind"] == "Secret")
    assert view(secret["metadata"])["name"] == "remark42-env"
    assert "namespace" not in view(secret["metadata"])
    assert compile_route(rows, catalog)
    view(secret["metadata"])["name"] = "foreign"
    with pytest.raises(ValueError, match=r"^unsupported Remark42 owner render$"):
        compile_route(rows, catalog)


def test_absent_nonsecret_namespace_and_explicit_null_secret_namespace_reject() -> None:
    catalog = yaml.safe_load(CATALOG.read_text())
    for kind in ("Service", "Secret"):
        rows = owner_render(owner="remark42")
        meta = next(view(o["metadata"]) for o in rows if o["kind"] == kind)
        if kind == "Secret":
            meta["namespace"] = None
        else:
            del meta["namespace"]
        with pytest.raises(ValueError, match=r"^unsupported Remark42 owner render$"):
            compile_route(rows, catalog)


def test_empty_remark42_render_is_not_a_route() -> None:
    with pytest.raises(ValueError, match=r"^unsupported Remark42 owner render$"):
        compile_route([], yaml.safe_load(CATALOG.read_text()))
