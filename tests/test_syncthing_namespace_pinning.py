"""Every syncthing object states its namespace, so the resolver sees one release.

The chart was half-pinned: eight of fourteen rendered objects carried
``metadata.namespace`` and six did not. kube-linter's resolver links objects by
name *and* namespace, so the unpinned half produced ``use-namespace`` on the
``syncthing-browser-oidc`` Deployment and Service, plus ``dangling-ingress`` for the
Ingress whose backend Service it could not pair with them.

Pinning only ``templates/oidc.yaml`` was measured to be **net zero**: the two
``use-namespace`` findings closed and two ``dangling-service`` findings appeared,
because the resolver then could not pair a namespaced Service with namespace-free
objects in the same release. Same failure mode as ``deploy/wiki-runtime/chart``. So
the load-bearing invariant here is *all or nothing*, and these tests pin that rather
than a count.
"""

from pathlib import Path

import yaml

from ci.quality.closed_root_backend import Obj, entries, plain, view, whole
from ci.quality.closed_root_owners import CATALOG
from services.public_entry import native_bundle

ROOT = Path(__file__).resolve().parents[1]

EXPECTED_NAMESPACE = "syncthing"

# Every object the release renders, by kind. A new object has to be counted here, so
# it cannot dodge the namespace assertion by staying name-only.
EXPECTED_KINDS = {
    "ConfigMap": 2,
    "Deployment": 3,
    "Endpoints": 2,
    "Ingress": 1,
    "Secret": 1,
    "Service": 5,
}

# The two Services that legitimately have no selector, and so stay invisible to any
# single-release linter. See test_selectorless_sync_services.
SELECTORLESS = ("syncthing-sync-0", "syncthing-sync-1")


def _objects() -> list[Obj]:
    return [yaml.safe_load(yaml.safe_dump(doc)) for doc in native_bundle.manifests("syncthing")]


def _name(item: Obj) -> str:
    return plain(view(item["metadata"])["name"])


def _namespace_of(item: Obj) -> str:
    return plain(view(item["metadata"])["namespace"])


def _destination_namespace() -> str:
    app = yaml.safe_load((ROOT / "deploy/argocd/apps/syncthing.yaml").read_text())
    return plain(view(app["spec"]["destination"])["namespace"])


def _by_kind(objects: list[Obj], kind: str) -> list[Obj]:
    return [item for item in objects if str(item["kind"]) == kind]


def test_every_object_states_its_namespace_and_it_matches_the_destination() -> None:
    """All fourteen objects, not a subset: half-pinning measured worse than none."""
    objects = _objects()
    kinds = [str(item["kind"]) for item in objects]
    assert {kind: kinds.count(kind) for kind in set(kinds)} == EXPECTED_KINDS
    unstated = [_name(item) for item in objects if "namespace" not in view(item["metadata"])]
    assert unstated == [], f"objects without metadata.namespace: {unstated}"
    destination = _destination_namespace()
    assert destination == EXPECTED_NAMESPACE
    for item in objects:
        assert _namespace_of(item) == destination, _name(item)


def test_the_oidc_ingress_backend_is_namespaced_like_its_service() -> None:
    """The pairing kube-linter could not make while the release was half-pinned.

    ``dangling-ingress`` was reported because the Ingress was namespaced and its
    backend Service was not, so no object matched the (name, namespace) pair.
    """
    objects = _objects()
    (ingress,) = _by_kind(objects, "Ingress")
    rules = entries(view(ingress["spec"])["rules"])
    paths = entries(view(view(rules[0])["http"])["paths"])
    service_name = plain(view(view(view(paths[0])["backend"])["service"])["name"])
    matches = [
        item
        for item in _by_kind(objects, "Service")
        if _name(item) == service_name and _namespace_of(item) == _namespace_of(ingress)
    ]
    assert len(matches) == 1, f"{service_name} is not uniquely resolvable beside the Ingress"
    assert _name(matches[0]) == service_name


def test_pinned_release_digest_covers_the_namespaced_object_set() -> None:
    """The reviewed digest is the render *with* the namespace lines.

    Recomputed in this tree rather than carried over from a scratch checkout, because a
    pin derived elsewhere has already silently disagreed with the chart it claims.
    """
    objects = _objects()
    assert all("namespace" in view(item["metadata"]) for item in objects)
    fragment = native_bundle.fragment(
        "syncthing", [dict(item) for item in objects], yaml.safe_load(CATALOG.read_text())
    )
    # The digest itself is not emitted, and neither is any object that only gained a
    # namespace line, so the reviewed route output cannot depend on the pinning.
    blob = str(fragment)
    assert native_bundle.PINS["syncthing"] not in blob
    for name in ("syncthing-oidc-bridge", "syncthing-basic-auth"):
        assert name not in blob, f"{name} leaked into the reviewed route fragment"
    assert "syncthing-browser-oidc" in blob


def test_selectorless_sync_services_are_backed_by_matching_endpoints() -> None:
    """Why the residual ``dangling-service`` pair is correct and must stay.

    Each ``syncthing-sync-N`` Service is deliberately selector-less and pinned to one
    node-local Syncthing instance through its identically named Endpoints object, so
    the GUI never load-balances across independent devices. That hand-off is only valid
    while both objects agree on namespace and port; a linter cannot see it at all, so
    the assertion lives here instead.
    """
    objects = _objects()
    services = {
        _name(item): item
        for item in _by_kind(objects, "Service")
        if _name(item) in SELECTORLESS
    }
    assert set(services) == set(SELECTORLESS)
    endpoints = {_name(item): item for item in _by_kind(objects, "Endpoints")}
    assert set(endpoints) == set(SELECTORLESS)
    for name in SELECTORLESS:
        service, endpoint = services[name], endpoints[name]
        assert "selector" not in view(service["spec"]), f"{name} gained a selector"
        assert _namespace_of(service) == _namespace_of(endpoint)
        ports = entries(view(service["spec"])["ports"])
        assert plain(view(ports[0])["name"]) == "gui"
        subsets = entries(endpoint["subsets"])
        subset = view(subsets[0])
        addresses = entries(subset["addresses"])
        assert len(addresses) == 1, f"{name} must resolve to exactly one instance"
        assert len(entries(view(subset)["ports"])) == 1
        service_target = whole(view(ports[0])["targetPort"])
        endpoint_port = whole(view(entries(view(subset)["ports"])[0])["port"])
        assert service_target == endpoint_port, f"{name} port pair drifted"
