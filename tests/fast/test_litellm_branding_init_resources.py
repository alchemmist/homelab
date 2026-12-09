"""litellm-branding require-existing-branding init container has resource bounds."""

import pathlib
from typing import Any

import yaml

from ci.quality.common import command

ROOT = pathlib.Path(__file__).resolve().parents[2]
CHART = ROOT / "charts" / "litellm-infra"


def render() -> dict[str, Any]:
    output = command(
        [
            "helm",
            "template",
            "litellm-infra",
            str(CHART),
            "--namespace",
            "litellm",
            "--show-only",
            "templates/branding.yaml",
        ],
        timeout=180,
    )
    for doc in yaml.safe_load_all(output.stdout):
        if (
            doc
            and doc.get("kind") == "Deployment"
            and "branding" in doc["metadata"]["name"]
        ):
            return doc["spec"]["template"]["spec"]
    raise AssertionError("branding Deployment not found")


def test_require_existing_branding_init_container_has_cpu_and_memory():
    pod = render()
    init = next(
        c for c in pod["initContainers"] if c["name"] == "require-existing-branding"
    )
    resources = init["resources"]
    assert "cpu" in resources["requests"]
    assert "memory" in resources["requests"]
    assert "cpu" in resources["limits"]
    assert "memory" in resources["limits"]
