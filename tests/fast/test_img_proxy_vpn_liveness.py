"""img-proxy service-vpn sidecar has TCP liveness matching its readiness."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import cast

import yaml

from ci.quality.common import command

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "charts" / "img-proxy"


def render_vpn() -> dict[str, object]:
    """Render with ArgoCD inline values and return the service-vpn container."""
    assert shutil.which("helm"), "helm unavailable"
    output = command(
        [
            "helm",
            "template",
            "img-proxy",
            str(CHART),
            "--namespace",
            "img-proxy",
            "--set",
            "publicWeb=true",
            "--show-only",
            "templates/deployment.yaml",
        ],
        timeout=180,
    )
    deployment = cast("dict[str, object]", yaml.safe_load(output.stdout))
    spec = cast("dict[str, object]", deployment["spec"])
    template = cast("dict[str, object]", spec["template"])
    pod = cast("dict[str, object]", template["spec"])
    containers = cast("list[dict[str, object]]", pod["containers"])
    return next(c for c in containers if c["name"] == "service-vpn")


def test_service_vpn_has_tcp_liveness() -> None:
    """Liveness reuses the readiness socket check; no fabricated endpoint."""
    container = render_vpn()
    liveness = cast("dict[str, object]", container["livenessProbe"])
    readiness = cast("dict[str, object]", container["readinessProbe"])
    assert "exec" in liveness
    assert liveness["exec"] == readiness["exec"]


def test_liveness_has_graceful_threshold() -> None:
    """Xray may briefly drop the socket during config reload.

    Liveness must not restart the pod on a single transient failure.
    """
    probe = cast("dict[str, object]", render_vpn()["livenessProbe"])
    failure_grace = 5
    initial_delay = 30
    assert cast("int", probe["failureThreshold"]) >= failure_grace
    assert cast("int", probe["initialDelaySeconds"]) >= initial_delay
