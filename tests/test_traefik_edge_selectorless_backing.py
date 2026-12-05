"""The selector-less traefik-edge Services are wired by hand, not dangling.

`charts/traefik-edge/templates/services.yaml` emits, per configured route, a
selector-less `Service` paired with an identically named `EndpointSlice` whose
`kubernetes.io/service-name` label points at that Service and whose single address
is the fixed VPN backend (`.Values.backendIP` / `.Values.nodeName`). This is the same
contract `docs/quality/syncthing-manifest-findings.md` describes for the two
`syncthing-sync-N` Services, and it is why four `kube-linter-dangling-service`
findings survive on this release: the rule resolves a Service only against rendered
Pod templates, never against `Endpoints`/`EndpointSlice`, so it reports
`service has no selector specified` for a deliberately hand-wired ClusterIP. The full
triage lives in `docs/quality/dangling-service-residuals.md`.

This test pins the *load-bearing* half of that contract instead of a count: if a route
ever loses its EndpointSlice (or the namespace / service-name link / port agreement
drifts), the hand-off is broken and the Service is genuinely dangling. A linter cannot
see that, so the assertion lives here.
"""

import pathlib
import shutil
import unittest

import yaml

from ci.quality.closed_root_backend import Obj, entries, plain, view, whole
from ci.quality.common import command

ROOT = pathlib.Path(__file__).resolve().parents[1]

CHART = ROOT / "charts/traefik-edge"
NAMESPACE = "traefik-edge"
RELEASE = "traefik-edge"

# The four selector-less routes the gate reports as `dangling-service`.
SELECTORLESS_ROUTES = ("panel", "subscriptions", "subscriptions-json", "trojan")


def _render() -> list[Obj]:
    """Render the chart with the offline harness command; no cluster access."""
    helm = shutil.which("helm")
    assert helm is not None
    result = command([helm, "template", RELEASE, str(CHART), "--namespace", NAMESPACE])
    return [doc for doc in (yaml.safe_load_all(result.stdout)) if isinstance(doc, dict)]


def _name(item: Obj) -> str:
    return plain(view(item["metadata"])["name"])


def _namespace_of(item: Obj) -> str:
    return plain(view(item["metadata"]).get("namespace", ""))


def _by_kind(docs: list[Obj], kind: str) -> list[Obj]:
    return [item for item in docs if str(item["kind"]) == kind]


def _configured_routes() -> list[str]:
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    return [plain(view(route)["name"]) for route in entries(view(values)["routes"])]


def _route_service_names() -> set[str]:
    return {f"{RELEASE}-{route}" for route in SELECTORLESS_ROUTES}


@unittest.skipUnless(shutil.which("helm"), "helm unavailable")
def test_selectorless_services_are_pinned_by_matching_endpointslices() -> None:
    """Each selector-less Service has an identically named EndpointSlice backend."""
    docs = _render()
    expected = _route_service_names()
    services = {_name(item): item for item in _by_kind(docs, "Service") if _name(item) in expected}
    assert set(services) == expected, (
        f"missing expected selector-less Services: {expected - set(services)}"
    )

    slices = {_name(item): item for item in _by_kind(docs, "EndpointSlice")}
    assert expected.issubset(slices), f"EndpointSlice backend missing for: {expected - set(slices)}"

    for service_name, service in services.items():
        spec = view(service["spec"])
        # The whole point: these carry no selector. If one ever gains one, this test
        # fails and the residual count changes, which is the review gate.
        assert "selector" not in spec, (
            f"{service_name} gained a selector; the residual triage in "
            "docs/quality/dangling-service-residuals.md no longer describes reality"
        )
        endpoint = slices[service_name]
        assert _namespace_of(service) == _namespace_of(endpoint)
        labels = view(view(endpoint["metadata"]).get("labels", {}))
        assert labels.get("kubernetes.io/service-name") == service_name
        # Exactly one backend address: node-pinned, not load-balanced.
        slice_endpoints = entries(endpoint["endpoints"])
        assert len(slice_endpoints) == 1, (
            f"{service_name} must resolve to exactly one backend address"
        )
        assert len(entries(view(slice_endpoints[0])["addresses"])) == 1
        # Service target port and EndpointSlice port agree.
        service_port = view(entries(spec["ports"])[0])
        slice_port = view(entries(endpoint["ports"])[0])
        assert whole(service_port["port"]) == whole(slice_port["port"]), (
            f"{service_name} port pair drifted"
        )


@unittest.skipUnless(shutil.which("helm"), "helm unavailable")
def test_service_name_links_are_unique_per_route() -> None:
    """No two routes collapse onto one backend object (a silent overlap bug)."""
    docs = _render()
    linked = [
        plain(view(view(item["metadata"]).get("labels", {})).get("kubernetes.io/service-name", ""))
        for item in _by_kind(docs, "EndpointSlice")
        if str(
            view(view(item["metadata"]).get("labels", {})).get("kubernetes.io/service-name", "")
        ).startswith(f"{RELEASE}-")
    ]
    assert len(linked) == len(set(linked)), f"routes share a backend object: {linked}"


@unittest.skipUnless(shutil.which("helm"), "helm unavailable")
def test_renderer_emits_one_service_and_one_slice_per_route() -> None:
    """Count invariant: N configured routes => N services + N slices for those routes."""
    docs = _render()
    routes = _configured_routes()
    suffixes = _route_service_names()
    services = [n for n in map(_name, _by_kind(docs, "Service")) if n in suffixes]
    slices = [n for n in map(_name, _by_kind(docs, "EndpointSlice")) if n in suffixes]
    assert len(services) == len(routes), (
        f"route/service count mismatch: routes={routes} services={services}"
    )
    assert len(slices) == len(routes), (
        f"route/EndpointSlice count mismatch: routes={routes} slices={slices}"
    )
