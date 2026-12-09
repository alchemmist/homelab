"""Offline render contract for the syncthing browser OIDC Pod's resource bounds.

kube-linter reports a zero CPU/memory request or limit per container, and that is a
real scheduling fact rather than lint noise: a container that states nothing
advertises nothing at admission time, so the numbers this repo reviews and the
numbers the kubelet enforces become different numbers.

Neither container in syncthing-browser-oidc stated any bound. Each is now bounded
from a precedent elsewhere in this repo rather than from a guess, and this file
pins both halves of that claim:

* oauth2-proxy reuses the bound charts/openhands/templates/socrat-oidc.yaml
  applies to the same image, so image identity is asserted here and the borrowed
  review cannot silently drift onto a different build.
* gui-bridge reuses the bound this same release already applies to the same stock
  nginx image in public-web-syncthing-proxy.

The last test pins the reasoning that made the change scheduling-neutral: every
new request and limit stays at or below what these releases already permitted, so
neither the Pod's effective request nor its ceiling moves.

The oauth2-proxy owner renders into the shared identity
namespace, not its own.
"""

from __future__ import annotations

import pathlib

import yaml

from ci.quality import charts
from ci.quality.closed_root_backend import Obj, entries, plain, view

ROOT = pathlib.Path(__file__).resolve().parents[2]

CHART = "charts/syncthing"
NAMESPACE = "syncthing"
RELEASE = "syncthing"
GATEWAY = "syncthing-browser-oidc"
NGINX_PROXY = "public-web-syncthing-proxy"
OAUTH2_PROXY = "oauth2-proxy"
GUI_BRIDGE = "gui-bridge"
POLICY = "policy"
SIBLING_CHART = "charts/openhands"
SIBLING_RELEASE = "openhands"
SIBLING_NAMESPACE = "identity"


def render(chart: str, release: str, namespace: str, values: tuple[str, ...] = ()) -> list[Obj]:
    """Render a reviewed release with exactly the inputs its Application declares."""
    target: charts.RenderTarget = {
        "id": f"contract-{release}-resource-bounds",
        "source": chart,
        "chart": ROOT / chart,
        "namespace": namespace,
        "release": release,
        "values": [ROOT / value for value in values],
        "parameters": [],
    }
    docs = charts.render(target)
    assert docs is not None, f"failed Helm render for {chart}"
    assert docs, f"empty Helm render for {chart}"
    return docs


def pod_containers(
    chart: str, release: str, namespace: str, name: str, values: tuple[str, ...] = ()
) -> dict[str, Obj]:
    """Return one Deployment's containers by name, rejecting hidden initContainers.

    The releases read here publish plain long-running Pods. If an initContainer ever
    appears it joins the effective-request maximum, so it is refused here rather than
    silently skipped by these comparisons.
    """
    matches = [
        obj
        for obj in render(chart, release, namespace, values)
        if obj.get("kind") == "Deployment" and plain(view(obj["metadata"])["name"]) == name
    ]
    assert len(matches) == 1, (name, len(matches))
    pod = view(view(view(view(matches[0])["spec"])["template"])["spec"])
    assert "initContainers" not in pod, f"unexpected initContainers in {name}"
    return {plain(view(item)["name"]): view(item) for item in entries(pod["containers"])}


def ours(name: str) -> dict[str, Obj]:
    """Containers of the Deployment under review in this release."""
    return pod_containers(CHART, RELEASE, NAMESPACE, name)


def sibling() -> Obj:
    """Return the already-reviewed oauth2-proxy container from the openhands release.

    The Application names this values file, and the chart fails
    to render without it, so reading the sibling's bound uses
    the same inputs production does.
    """
    containers = pod_containers(
        SIBLING_CHART,
        SIBLING_RELEASE,
        SIBLING_NAMESPACE,
        f"{SIBLING_RELEASE}-oidc",
        (f"deploy/{SIBLING_RELEASE}/values.yaml",),
    )
    assert OAUTH2_PROXY in containers, sorted(containers)
    return containers[OAUTH2_PROXY]


def quantity(value: object) -> float:
    """Return one Kubernetes quantity as a comparable number of cores or bytes."""
    text = plain(value)
    for suffix, scale in (("Gi", 1024.0**3), ("Mi", 1024.0**2), ("Ki", 1024.0)):
        if text.endswith(suffix):
            return float(text[: -len(suffix)]) * scale
    if text.endswith("m"):
        return float(text[:-1]) / 1000
    return float(text)


def bounds(container: Obj) -> Obj:
    """Return a container's resources map."""
    return view(container["resources"])


def bound(container: Obj, field: str, key: str) -> float:
    """Return one numeric bound from a container's resources map."""
    return quantity(view(bounds(container)[field])[key])


def values_text(*path_parts: str) -> Obj:
    """Read one checked-in values file as a mapping."""
    return view(yaml.safe_load((ROOT.joinpath(*path_parts)).read_text()))


def test_both_gateway_containers_state_cpu_and_memory() -> None:
    """Close the per-container zero check kube-linter reported for this Pod."""
    containers = ours(GATEWAY)
    assert set(containers) == {OAUTH2_PROXY, GUI_BRIDGE}, sorted(containers)
    for name, container in containers.items():
        for field in ("requests", "limits"):
            assert bound(container, field, "cpu") > 0, (name, field, "cpu")
            assert bound(container, field, "memory") > 0, (name, field, "memory")


def test_oauth2_proxy_bound_tracks_the_same_image_in_the_other_release() -> None:
    """The borrowed review stays tied to the image, not to a number typed twice.

    charts/openhands/templates/socrat-oidc.yaml already bounds oauth2-proxy, and
    copying those values transfers that review only while both charts run the same
    immutable build. Image and bound are both read from checked-in inputs here, so
    either side moving fails this test instead of quietly orphaning the rationale.
    """
    ours_proxy = ours(GATEWAY)[OAUTH2_PROXY]
    ours_image = plain(view(values_text("charts/syncthing/values.yaml")["browserOIDC"])["image"])
    theirs_image = plain(view(values_text("deploy/openhands/values.yaml")["oidc"])["image"])
    assert ours_image == theirs_image, "the two oauth2-proxy builds diverged"

    other = sibling()
    for field in ("requests", "limits"):
        for key in ("cpu", "memory"):
            assert bound(ours_proxy, field, key) == bound(other, field, key), (field, key)


def test_gui_bridge_bound_tracks_the_same_nginx_in_this_release() -> None:
    """The bridge reuses the nginx bound this release already carries, by comparison."""
    proxy = ours(NGINX_PROXY)[POLICY]
    bridge = ours(GATEWAY)[GUI_BRIDGE]

    public = view(
        view(values_text("charts/syncthing/values.yaml")["publicEntry"])["syncthingPolicyProxy"]
    )
    image = plain(public["image"])
    assert plain(bridge["image"]).strip('"') == image
    assert plain(proxy["image"]).strip('"') == image

    assert bounds(bridge) == bounds(proxy)


def test_new_bounds_never_raise_the_pod_above_an_already_reviewed_bound() -> None:
    """Pin the scheduling-neutral claim: nothing exceeds a bound already in use.

    The scheduler takes the maximum request over containers, so a container at or
    below the bounds already stated for the same images cannot change where the Pod
    is placed. The nginx ceiling is public-web-syncthing-proxy in this release and
    the oauth2-proxy ceiling is that same image's other reviewed use in openhands.
    """
    proxy = ours(NGINX_PROXY)[POLICY]
    other = sibling()
    for name, container in ours(GATEWAY).items():
        ceiling = other if name == OAUTH2_PROXY else proxy
        for field in ("requests", "limits"):
            for key in ("cpu", "memory"):
                assert bound(container, field, key) <= bound(ceiling, field, key), (
                    name,
                    field,
                    key,
                )
