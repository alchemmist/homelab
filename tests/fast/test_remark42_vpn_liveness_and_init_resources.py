"""remark42 service-vpn has liveness; prepare-theme init container is bounded."""

from __future__ import annotations

import shutil
from pathlib import Path

import yaml

from ci.quality.closed_root_backend import Obj, entries, view, whole
from ci.quality.common import command

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "charts" / "remark42"

LIVENESS_FAILURE_THRESHOLD = 5
LIVENESS_INITIAL_DELAY_SECONDS = 30


def render() -> Obj:
    """Render the remark42 pod spec with the public web overlay enabled."""
    assert shutil.which("helm"), "helm unavailable"
    output = command(
        [
            "helm",
            "template",
            "remark42",
            str(CHART),
            "--namespace",
            "remark42",
            "--set",
            "publicWeb=true",
            "--show-only",
            "templates/deployment.yaml",
        ],
        timeout=180,
    )
    return view(yaml.safe_load(output.stdout)["spec"]["template"]["spec"])


def _container(pod: Obj, name: str) -> Obj:
    """Return the named pod container view."""
    return view(next(c for c in entries(pod["containers"]) if view(c)["name"] == name))


def _init_container(pod: Obj, name: str) -> Obj:
    """Return the named pod init container view."""
    return view(next(c for c in entries(pod["initContainers"]) if view(c)["name"] == name))


def test_service_vpn_liveness_mirrors_readiness() -> None:
    """Same socket command as readiness; no invented health endpoint."""
    pod = render()
    vpn = _container(pod, "service-vpn")
    assert "livenessProbe" in vpn
    liveness = view(vpn["livenessProbe"])
    readiness = view(vpn["readinessProbe"])
    assert liveness["exec"] == readiness["exec"]


def test_service_vpn_liveness_has_graceful_threshold() -> None:
    liveness = view(_container(render(), "service-vpn")["livenessProbe"])
    assert whole(liveness["failureThreshold"]) >= LIVENESS_FAILURE_THRESHOLD
    assert whole(liveness["initialDelaySeconds"]) >= LIVENESS_INITIAL_DELAY_SECONDS


def test_prepare_theme_has_cpu_and_memory_limits() -> None:
    theme = _init_container(render(), "prepare-theme")
    resources = view(theme["resources"])
    requests = view(resources["requests"])
    limits = view(resources["limits"])
    assert "cpu" in requests
    assert "memory" in requests
    assert "cpu" in limits
    assert "memory" in limits
