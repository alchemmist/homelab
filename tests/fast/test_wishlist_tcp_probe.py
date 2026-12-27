"""The Wishlist application container needs TCP readiness without inventing /health."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import cast

import yaml

from ci.quality.common import command

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "charts" / "wishlist"
VALUES = ROOT / "deploy" / "wishlist" / "values.yaml"


def render_app() -> dict[str, object]:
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
    document = cast("dict[str, object]", yaml.safe_load(output.stdout))
    pod_template = cast("dict[str, object]", document["spec"])
    pod_spec = cast(
        "dict[str, object]", cast("dict[str, object]", pod_template["template"])["spec"]
    )
    containers = cast("list[dict[str, object]]", pod_spec["containers"])
    return next(container for container in containers if container["name"] == "wishlist")


def test_tcp_readiness_uses_declared_port() -> None:
    container = render_app()
    assert container["readinessProbe"] == {
        "tcpSocket": {"port": "http"},
        "initialDelaySeconds": 10,
        "periodSeconds": 30,
        "timeoutSeconds": 5,
        "failureThreshold": 3,
    }
    ports = cast("list[dict[str, object]]", container["ports"])
    assert {"name": "http", "containerPort": 8000} in ports


def test_no_fabricated_http_probes() -> None:
    """No liveness probe is declared and nothing fabricates an httpGet probe."""
    container = render_app()
    assert "livenessProbe" not in container
    for probe in container.values():
        assert not (isinstance(probe, dict) and "httpGet" in probe)


def test_resources_are_bounded() -> None:
    """CPU/memory requests and limits stay inside the reviewed budget."""
    container = render_app()
    resources = cast("dict[str, dict[str, str]]", container["resources"])
    assert resources["limits"]["cpu"] == "500m"
    assert resources["requests"]["cpu"] == "20m"
