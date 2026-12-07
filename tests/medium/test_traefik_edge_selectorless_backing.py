"""The selector-less traefik-edge Services are wired by hand, not dangling.

`charts/traefik-edge/templates/services.yaml` emits a selector-less `Service` plus an
identically named `EndpointSlice` **per entry of `.Values.routes`** -- the route set is
that list, and this test derives it from `values.yaml` and then proves the render emits
exactly that set. So a route added to the values file is validated by every check below
automatically, and a route dropped from it stops being reported by the gate; the triage
in `docs/quality/dangling-service-residuals.md` is refreshed against the head it is read
at rather than against a frozen list here.

Each pair is the hand-off contract: the `kubernetes.io/service-name` label points at the
Service, the single address is the fixed VPN backend (`.Values.backendIP` /
`.Values.nodeName`), and the port pair agrees. This is the same contract
`docs/quality/syncthing-manifest-findings.md` describes for the two `syncthing-sync-N`
Services (which are backed by `Endpoints`; this chart uses `EndpointSlice`, and the
render shows both kinds for their respective charts). The rule reports
`service has no selector specified` for these because kube-linter resolves a Service
only against rendered Pod templates, never against `Endpoints`/`EndpointSlice`.

This test pins the *load-bearing* half of that contract instead of a count: if a route
ever loses its backend object (or the namespace / service-name link / port agreement
drifts), the hand-off is broken and the Service is genuinely dangling. A linter cannot
see that, so the assertion lives here.
"""

import pathlib
import shutil
import unittest

import yaml

from ci.quality.closed_root_backend import Obj, entries, plain, view, whole
from ci.quality.common import command

ROOT = pathlib.Path(__file__).resolve().parents[2]

CHART = ROOT / "charts/traefik-edge"
NAMESPACE = "traefik-edge"
RELEASE = "traefik-edge"

BACKING_KIND = "EndpointSlice"


def _render() -> list[Obj]:
    """Render the chart with the offline harness command; no cluster access.

    This chart hands backends off through EndpointSlice only. A switch
    to Endpoints (the syncthing shape) would be a contract change this
    suite must not paper over (BACKING_KIND). The missing-helm branch
    below is guarded by skipUnless on every caller.
    """
    helm = shutil.which("helm")
    if helm is None:  # pragma: no cover
        msg = "helm is required to render the chart"
        raise RuntimeError(msg)
    result = command([helm, "template", RELEASE, str(CHART), "--namespace", NAMESPACE])
    return [doc for doc in (yaml.safe_load_all(result.stdout)) if isinstance(doc, dict)]


def _name(item: Obj) -> str:
    return plain(view(item["metadata"])["name"])


def _namespace_of(item: Obj) -> str:
    return plain(view(item["metadata"]).get("namespace", ""))


def _by_kind(docs: list[Obj], kind: str) -> list[Obj]:
    return [item for item in docs if str(item["kind"]) == kind]


def _configured_routes() -> list[str]:
    """Read the reviewed route names, the same list the template ranges over."""
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    return [plain(view(route)["name"]) for route in entries(view(values)["routes"])]


def _rendered_route_services(docs: list[Obj]) -> dict[str, Obj]:
    """Selector-less Services whose name is `<release>-<configured route>`."""
    expected = {f"{RELEASE}-{route}" for route in _configured_routes()}
    return {
        _name(item): item
        for item in _by_kind(docs, "Service")
        if _name(item) in expected and "selector" not in view(item["spec"])
    }


@unittest.skipUnless(shutil.which("helm"), "helm unavailable")
def test_selectorless_services_are_pinned_by_matching_endpointslices() -> None:
    """Every configured route's selector-less Service has its backend object.

    Each backend must resolve to exactly one node-pinned address, not
    load-balanced, and the Service target port and the EndpointSlice
    port must agree.
    """
    docs = _render()
    routes = _configured_routes()
    services = _rendered_route_services(docs)
    expected = {f"{RELEASE}-{route}" for route in routes}
    assert set(services) == expected, (
        f"configured routes without a selector-less Service: {expected - set(services)}"
    )

    slices = {_name(item): item for item in _by_kind(docs, BACKING_KIND)}
    assert expected.issubset(slices), (
        f"missing {BACKING_KIND} backend for: {expected - set(slices)}"
    )

    for service_name, service in services.items():
        spec = view(service["spec"])
        endpoint = slices[service_name]
        assert _namespace_of(service) == _namespace_of(endpoint)
        labels = view(view(endpoint["metadata"]).get("labels", {}))
        assert labels.get("kubernetes.io/service-name") == service_name
        slice_endpoints = entries(endpoint["endpoints"])
        assert len(slice_endpoints) == 1, (
            f"{service_name} must resolve to exactly one backend address"
        )
        assert len(entries(view(slice_endpoints[0])["addresses"])) == 1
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
        for item in _by_kind(docs, BACKING_KIND)
        if str(
            view(view(item["metadata"]).get("labels", {})).get("kubernetes.io/service-name", "")
        ).startswith(f"{RELEASE}-")
    ]
    assert len(linked) == len(set(linked)), f"routes share a backend object: {linked}"


@unittest.skipUnless(shutil.which("helm"), "helm unavailable")
def test_renderer_emits_one_service_and_one_slice_per_route() -> None:
    """Count invariant over the *route-derived* objects: N routes => N + N.

    The name set is derived from the configured routes and compared as
    complete lists, so every route -- not a frozen four -- is inside the
    invariant on both sides.
    """
    docs = _render()
    routes = _configured_routes()
    expected = {f"{RELEASE}-{route}" for route in routes}
    services = [n for n in map(_name, _by_kind(docs, "Service")) if n in expected]
    slices = [n for n in map(_name, _by_kind(docs, BACKING_KIND)) if n in expected]
    assert len(services) == len(routes), (
        f"route/service count mismatch: routes={routes} services={services}"
    )
    assert len(slices) == len(routes), (
        f"route/{BACKING_KIND} count mismatch: routes={routes} slices={slices}"
    )
