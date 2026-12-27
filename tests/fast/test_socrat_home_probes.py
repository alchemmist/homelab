"""socrat-home is an nginx static-site container; HTTP probes on / are real."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import cast

import yaml

from ci.quality.common import command

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "charts" / "socrat-home"
VALUES = ROOT / "deploy" / "socrat-home" / "values.yaml"


def render_app() -> dict[str, object]:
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
    document = cast("dict[str, object]", yaml.safe_load(output.stdout))
    pod_template = cast("dict[str, object]", document["spec"])
    pod_spec = cast(
        "dict[str, object]", cast("dict[str, object]", pod_template["template"])["spec"]
    )
    containers = cast("list[dict[str, object]]", pod_spec["containers"])
    return next(container for container in containers if container["name"] == "nginx")


def test_port_is_named_http() -> None:
    container = render_app()
    ports = cast("list[dict[str, object]]", container["ports"])
    assert {"name": "http", "containerPort": 80} in ports


def test_readiness_probe_serves_index() -> None:
    """Nginx with a ConfigMap-backed index is ready as soon as it serves /."""
    container = render_app()
    readiness = cast(
        "dict[str, object]", cast("dict[str, object]", container["readinessProbe"])["httpGet"]
    )
    assert readiness["path"] == "/"
    assert readiness["port"] == "http"


def test_liveness_probe_prevents_zombie_nginx() -> None:
    """If the worker dies nginx stops serving; liveness restarts the pod."""
    container = render_app()
    liveness = cast("dict[str, object]", container["livenessProbe"])
    http = cast("dict[str, object]", liveness["httpGet"])
    assert http["path"] == "/"
    assert http["port"] == "http"
    startup_grace_seconds = 15
    delay = cast("int", liveness["initialDelaySeconds"])
    assert delay >= startup_grace_seconds
