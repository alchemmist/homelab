"""Offline owner-render and fail-closed adapter checks."""

import copy

import pytest
import yaml

from ci.quality.closed_root_backend import view
from ci.quality.closed_root_owners import CATALOG, owner_render
from services.public_entry.routes.format_quorum import compile_route
from tests.support.entry_route_view import load_balancer_of, metadata_name, path_of, router_of


def test_owner_render_and_drift() -> None:
    """Verify owner render and the native Prefix rule retention.

    Native Prefix / carries no method restriction, so
    POST /api/format is retained.
    """
    objects = owner_render(owner="format-quorum")
    catalog = yaml.safe_load(CATALOG.read_text())
    result = compile_route(objects, catalog)
    router = router_of(result, "format_quorum-web")
    assert router["entryPoints"] == ["websecure"]
    assert router["tls"] == {}
    assert router["rule"] == "Host(`fq.alchemmist.xyz`) && PathPrefix(`/`)"
    assert load_balancer_of(result, "format_quorum-native")["servers"] == [
        {"url": "http://format-quorum.format-quorum.svc.cluster.local:80"}
    ]
    drift = copy.deepcopy(objects)
    path_of(next(o for o in drift if o["kind"] == "Ingress"), 0)["path"] = "/api/format"
    with pytest.raises(ValueError, match="unreviewed formatter owner set"):
        compile_route(drift, catalog)
    with pytest.raises(ValueError, match="unreviewed formatter owner set"):
        compile_route(objects, {"hosts": {}})


def test_formatter_resource_inventory_and_deployment_pin_are_independent() -> None:
    objects = owner_render(owner="format-quorum")
    catalog = yaml.safe_load(CATALOG.read_text())
    missing = [o for o in objects if metadata_name(o) != "format-quorum-tests"]
    with pytest.raises(ValueError, match="unreviewed formatter owner set"):
        compile_route(missing, catalog)
    deployment = next(o for o in objects if o["kind"] == "Deployment")
    view(view(deployment["metadata"]).setdefault("annotations", {}))["test.invalid/drift"] = "1"
    with pytest.raises(ValueError, match="unsupported Format Quorum owner render"):
        compile_route(objects, catalog)
