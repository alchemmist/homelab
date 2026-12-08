"""img-proxy service-vpn sidecar has TCP liveness matching its readiness."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import yaml

from ci.quality.common import command

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "charts" / "img-proxy"


def render_vpn() -> dict[str, Any]:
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
    pod = yaml.safe_load(output.stdout)["spec"]["template"]["spec"]
    return next(c for c in pod["containers"] if c["name"] == "service-vpn")


def test_service_vpn_has_tcp_liveness():
    container = render_vpn()
    liveness = container["livenessProbe"]
    assert "exec" in liveness
    # Same socket check as readiness — no fabricated health endpoint.
    assert liveness["exec"] == container["readinessProbe"]["exec"]


def test_liveness_has_graceful_threshold():
    """Xray may briefly drop the socket during config reload; liveness must not
    restart the pod on a single transient failure."""
    liveness = render_vpn()["livenessProbe"]
    assert liveness["failureThreshold"] >= 5
    assert liveness["initialDelaySeconds"] >= 30
