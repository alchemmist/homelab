"""Owner-render admission and fail-closed drift for the wiki adapter."""

from copy import deepcopy

import pytest
import yaml

from ci.quality.closed_root_backend import view
from ci.quality.closed_root_owners import CATALOG, owner_render
from services.public_entry.routes.wiki import compile_route
from tests.support.entry_route_view import load_balancer_of, metadata_name, path_of, router_of


def test_owner_render_and_drift() -> None:
    objects = owner_render(owner="wiki-runtime")
    catalog = yaml.safe_load(CATALOG.read_text())
    result = compile_route(objects, catalog)
    assert router_of(result, "wiki-root")["tls"] == {}
    assert load_balancer_of(result, "wiki-native")["servers"] == [
        {"url": "http://wiki-runtime-wiki.wiki.svc.cluster.local:8080"}
    ]
    changed = deepcopy(objects)
    ingress = next(o for o in changed if o["kind"] == "Ingress")
    path_of(ingress, 0)["path"] = "/subset"
    with pytest.raises(ValueError, match="unsupported wiki resource"):
        compile_route(changed, catalog)
    with pytest.raises(ValueError, match="unsupported wiki resource"):
        compile_route([], catalog)


def test_changed_config_is_not_an_approved_wiki_runtime() -> None:
    objects = owner_render(owner="wiki-runtime")
    (cfg,) = [
        o for o in objects if o["kind"] == "ConfigMap" and metadata_name(o) == "wiki-runtime-wiki"
    ]
    view(cfg["data"])["extra"] = "unreviewed"
    with pytest.raises(ValueError, match=r"^unsupported wiki owner semantics$"):
        compile_route(objects, yaml.safe_load(CATALOG.read_text()))
