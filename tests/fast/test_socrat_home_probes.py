"""socrat-home is an nginx static-site container; HTTP probes on / are real."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import yaml

from ci.quality.common import command

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "charts" / "socrat-home"
VALUES = ROOT / "deploy" / "socrat-home" / "values.yaml"


def render_app() -> dict[str, Any]:
    """Render with deployed values and return the nginx container."""
    assert shutil.which("helm"), "helm unavailable"
    output = command(
        [
            "helm",
            "template",
            "socrat-home",
            str(CHART),
            "--namespace",
            "socrat-home",
            "--values",
            str(VALUES),
            "--show-only",
            "templates/deployment.yaml",
        ],
        timeout=180,
    )
    pod = yaml.safe_load(output.stdout)["spec"]["template"]["spec"]
    return next(
        container for container in pod["containers"] if container["name"] == "nginx"
    )


def test_port_is_named_http():
    container = render_app()
    assert {"name": "http", "containerPort": 80} in container["ports"]


def test_readiness_probe_serves_index():
    """Nginx with a ConfigMap-backed index is ready as soon as it serves /."""
    container = render_app()
    assert container["readinessProbe"]["httpGet"]["path"] == "/"
    assert container["readinessProbe"]["httpGet"]["port"] == "http"


def test_liveness_probe_prevents_zombie_nginx():
    """If the worker dies nginx stops serving; liveness restarts the pod."""
    container = render_app()
    assert container["livenessProbe"]["httpGet"]["path"] == "/"
    assert container["livenessProbe"]["httpGet"]["port"] == "http"
    assert container["livenessProbe"]["initialDelaySeconds"] >= 15
