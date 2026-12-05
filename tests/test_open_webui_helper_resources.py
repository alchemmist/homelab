"""Offline render contract for the open-webui helper containers' resource bounds.

kube-linter reports a zero CPU/memory request or limit per container, and an
initContainer counts like any other container. That matters beyond lint noise:
the scheduler computes a Pod's effective request as the *maximum* over its
containers, not the sum. A resource-less gate therefore advertises nothing and
then silently dominates scheduling for its whole start-up window.

The bounds chosen here are only safe while they stay under the workload
container they share a Pod with, so this file pins both halves of that claim:
every container is non-zero, and no helper exceeds the app container it runs
next to. Raising a helper above the app container, or dropping a bound, fails
here rather than at the next capacity review.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

from ci.quality import charts

RELEASE = "open-webui"
CHART = "charts/open-webui"
NAMESPACE = "llm"

# Helper containers that run to completion before or beside the app container.
HELPERS = ("require-verified-migration", "prepare-tool-guard")
APP = "open-webui"


def render() -> list[dict]:
    """Render the owning chart exactly as Argo CD does: chart defaults, llm namespace."""
    target = {
        "id": "contract-open-webui-resources",
        "source": CHART,
        "chart": ROOT / CHART,
        "namespace": NAMESPACE,
        "release": RELEASE,
        "values": [],
        "parameters": [],
    }
    result = charts.render(target)
    assert result, f"empty or failed Helm render for {CHART}"
    return result


def quantity(value: object) -> float:
    """Return one Kubernetes quantity as a comparable number of cores or bytes."""
    text = str(value)
    if text.endswith("Mi"):
        return float(text[:-2]) * (1024**2)
    if text.endswith("Gi"):
        return float(text[:-2]) * (1024**3)
    if text.endswith("m"):
        return float(text[:-1]) / 1000
    return float(text)


def pod_spec() -> dict:
    """Return the open-webui Deployment's Pod spec."""
    deployment = next(
        obj
        for obj in render()
        if obj.get("kind") == "Deployment" and obj["metadata"]["name"] == RELEASE
    )
    spec = deployment["spec"]["template"]["spec"]
    return spec


def test_every_open_webui_container_bounds_cpu_and_memory() -> None:
    """Close kube-linter's per-container zero check for every container in the Pod."""
    spec = pod_spec()
    helpers = [c for c in spec["initContainers"] if c["name"] in HELPERS]
    assert {c["name"] for c in helpers} == set(HELPERS), "helper containers disappeared"
    app = next(c for c in spec["containers"] if c["name"] == APP)

    for container in helpers + [app]:
        resources = container["resources"]
        for field in ("limits", "requests"):
            bound = resources[field]
            assert quantity(bound["cpu"]) > 0, (container["name"], field, "cpu")
            assert quantity(bound["memory"]) > 0, (container["name"], field, "memory")


def test_helpers_never_raise_the_effective_pod_request() -> None:
    """Pin the claim that made adding these bounds scheduling-neutral.

    The scheduler takes the maximum request over containers, so a helper at or
    below the app container changes nothing about where the Pod can be placed.
    """
    spec = pod_spec()
    app = next(c for c in spec["containers"] if c["name"] == APP)

    for helper in spec["initContainers"]:
        if helper["name"] not in HELPERS:
            continue
        for field in ("limits", "requests"):
            for key in ("cpu", "memory"):
                assert quantity(helper["resources"][field][key]) <= quantity(
                    app["resources"][field][key]
                ), (helper["name"], field, key)
