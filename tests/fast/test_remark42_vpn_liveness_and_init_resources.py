"""remark42 service-vpn has liveness; prepare-theme init container is bounded."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import yaml

from ci.quality.common import command

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "charts" / "remark42"


def render() -> dict[str, Any]:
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
    return yaml.safe_load(output.stdout)["spec"]["template"]["spec"]


def _container(pod: dict, name: str) -> dict:
    return next(c for c in pod["containers"] if c["name"] == name)


def _init_container(pod: dict, name: str) -> dict:
    return next(c for c in pod["initContainers"] if c["name"] == name)


def test_service_vpn_liveness_mirrors_readiness():
    pod = render()
    vpn = _container(pod, "service-vpn")
    assert "livenessProbe" in vpn
    # Same socket command as readiness — no invented health endpoint.
    assert vpn["livenessProbe"]["exec"] == vpn["readinessProbe"]["exec"]


def test_service_vpn_liveness_has_graceful_threshold():
    liveness = _container(render(), "service-vpn")["livenessProbe"]
    assert liveness["failureThreshold"] >= 5
    assert liveness["initialDelaySeconds"] >= 30


def test_prepare_theme_has_cpu_and_memory_limits():
    theme = _init_container(render(), "prepare-theme")
    resources = theme["resources"]
    assert "cpu" in resources["requests"]
    assert "memory" in resources["requests"]
    assert "cpu" in resources["limits"]
    assert "memory" in resources["limits"]
