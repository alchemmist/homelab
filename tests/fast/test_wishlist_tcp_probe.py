"""The Wishlist application container needs TCP readiness without inventing /health."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import yaml

from ci.quality.common import command

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "charts" / "wishlist"
VALUES = ROOT / "deploy" / "wishlist" / "values.yaml"


def render_app() -> dict[str, Any]:
    """Render with deployed values and return the Wishlist container."""
    assert shutil.which("helm"), "helm unavailable"
    output = command(
        [
            "helm",
            "template",
            "wishlist",
            str(CHART),
            "--namespace",
            "wishlist",
            "--values",
            str(VALUES),
            "--show-only",
            "templates/deployment.yaml",
        ],
        timeout=180,
    )
    pod = yaml.safe_load(output.stdout)["spec"]["template"]["spec"]
    return next(
        container for container in pod["containers"] if container["name"] == "wishlist"
    )


def test_tcp_readiness_uses_declared_port():
    container = render_app()
    assert container["readinessProbe"] == {
        "tcpSocket": {"port": "http"},
        "initialDelaySeconds": 10,
        "periodSeconds": 30,
        "timeoutSeconds": 5,
        "failureThreshold": 3,
    }
    assert {"name": "http", "containerPort": 8000} in container["ports"]


def test_no_fabricated_http_probes():
    container = render_app()
    assert "livenessProbe" not in container
    for probe in container.values():
        assert "httpGet" not in probe


def test_resources_are_bounded():
    container = render_app()
    assert container["resources"]["limits"]["cpu"] == "500m"
    assert container["resources"]["requests"]["cpu"] == "20m"
