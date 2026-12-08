"""umami main container has CPU/memory requests and memory limit (no CPU limit)."""

import pathlib

import yaml

from ci.quality.common import command

ROOT = pathlib.Path(__file__).resolve().parents[2]


def _resources() -> dict:
    output = command(
        [
            "helm",
            "template",
            "umami",
            str(ROOT / "charts" / "umami"),
            "--namespace",
            "umami",
            "--show-only",
            "templates/deployment.yaml",
        ],
        timeout=180,
    )
    container = yaml.safe_load(output.stdout)["spec"]["template"]["spec"]["containers"][
        0
    ]
    assert container["name"] == "umami"
    return container["resources"]


def test_umami_requests_cpu_and_memory():
    requests = _resources()["requests"]
    assert requests["cpu"] == "10m"
    assert requests["memory"] == "384Mi"
    assert requests["ephemeral-storage"] == "64Mi"


def test_umami_caps_memory_but_not_cpu():
    limits = _resources()["limits"]
    assert limits["memory"] == "768Mi"
    assert "cpu" not in limits


def test_umami_closed_root_digest_matches_current_render():
    from services.public_entry.routes.umami import DEPLOYMENT_SHA256

    output = command(
        [
            "helm",
            "template",
            "umami",
            str(ROOT / "charts" / "umami"),
            "--namespace",
            "umami",
            "--show-only",
            "templates/deployment.yaml",
        ],
        timeout=180,
    )
    import hashlib
    import json

    deployment = yaml.safe_load(output.stdout)
    encoded = json.dumps(deployment, sort_keys=True, separators=(",", ":")).encode()
    assert hashlib.sha256(encoded).hexdigest() == DEPLOYMENT_SHA256
