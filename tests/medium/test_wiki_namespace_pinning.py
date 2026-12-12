"""Rendered wiki objects state their namespace, so the destination is a fact not an assumption.

The chart used to leave ``metadata.namespace`` off every object and rely on the
Application destination plus Helm's implicit injection. kube-linter could then only
report that the namespace was unasserted, and nothing offline proved the release
actually lands in ``wiki``. ``owner_render`` reads ``destination.namespace`` out of
``deploy/argocd/apps/wiki-runtime.yaml`` and renders with it, so these assertions bind
the destination, the rendered namespace, and the FQDN the entry route already
constructs into one closed loop.

EXPECTED_KINDS lists every object the reviewed release renders,
by kind. A new object has to be counted there too, so it cannot
silently dodge the namespace assertion by staying name-only.
"""

from pathlib import Path

import yaml

from ci.quality.closed_root_backend import Obj, entries, plain, view
from ci.quality.closed_root_owners import CATALOG, owner_render
from services.public_entry.routes.wiki import compile_route
from tests.support.entry_route_view import Doc, load_balancer_of

ROOT = Path(__file__).resolve().parents[2]

EXPECTED_NAMESPACE = "wiki"
EXPECTED_NAME = "wiki-runtime-wiki"
APP_PATH = Path("deploy/argocd/apps/wiki-runtime.yaml")

EXPECTED_KINDS = {
    "ConfigMap": 3,
    "Deployment": 1,
    "Ingress": 1,
    "Service": 1,
}


def _objects() -> list[Obj]:
    return owner_render(owner="wiki-runtime")


def _destination_namespace() -> str:
    app = yaml.safe_load((ROOT / APP_PATH).read_text())
    return plain(view(app["spec"]["destination"])["namespace"])


def _name(item: Obj) -> str:
    return plain(view(item["metadata"])["name"])


def _namespace_of(item: Obj) -> str:
    return plain(view(item["metadata"])["namespace"])


def test_reviewed_release_renders_into_the_wiki_namespace() -> None:
    """The Application destination and the render agree, offline."""
    assert _destination_namespace() == EXPECTED_NAMESPACE
    objects = _objects()
    kinds = [str(item["kind"]) for item in objects]
    assert {kind: kinds.count(kind) for kind in set(kinds)} == EXPECTED_KINDS
    for item in objects:
        assert _namespace_of(item) == EXPECTED_NAMESPACE, _name(item)


def test_every_object_states_its_namespace_literally() -> None:
    """Pin the whole chart or none of it: half-pinning was measured to be worse.

    Naming the namespace on the Service and Ingress alone made kube-linter report the
    Service as dangling, because its cross-object resolver then could not pair the
    namespaced Service with a namespace-free Pod template.
    """
    objects = _objects()
    assert len(objects) == sum(EXPECTED_KINDS.values())
    stated = [item for item in objects if "namespace" in view(item["metadata"])]
    assert len(stated) == len(objects)
    assert {_name(item) for item in stated} == {
        EXPECTED_NAME,
        f"{EXPECTED_NAME}-observer-membership",
        f"{EXPECTED_NAME}-static",
    }


def test_pinned_namespace_matches_the_service_fqdn_the_route_uses() -> None:
    """The namespace the entry route dials is the namespace the objects claim."""
    objects = _objects()
    (service,) = [item for item in objects if item["kind"] == "Service"]
    assert _name(service) == EXPECTED_NAME
    route: Doc = compile_route(objects, yaml.safe_load(CATALOG.read_text()))
    servers = entries(load_balancer_of(route, "wiki-native")["servers"])
    url = plain(view(servers[0])["url"])
    assert url == f"http://{EXPECTED_NAME}.{_namespace_of(service)}.svc.cluster.local:8080"
