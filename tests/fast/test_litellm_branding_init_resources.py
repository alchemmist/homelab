"""litellm-branding require-existing-branding init container has resource bounds."""

import pathlib
from typing import cast

import yaml

from ci.quality.common import command

ROOT = pathlib.Path(__file__).resolve().parents[2]
CHART = ROOT / "charts" / "litellm-infra"


def render() -> dict[str, object]:
    """Render only the branding Deployment and return its pod spec."""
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
        if isinstance(doc, dict) and doc.get("kind") == "Deployment":
            metadata = cast("dict[str, object]", doc["metadata"])
            if "branding" in str(metadata["name"]):
                template = cast(
                    "dict[str, object]", cast("dict[str, object]", doc["spec"])["template"]
                )
                return cast("dict[str, object]", template["spec"])
    missing_message = "branding Deployment not found"
    raise AssertionError(missing_message)


def test_require_existing_branding_init_container_has_cpu_and_memory() -> None:
    pod = render()
    init_containers = cast("list[dict[str, object]]", pod["initContainers"])
    init = next(c for c in init_containers if c["name"] == "require-existing-branding")
    resources = cast("dict[str, object]", init["resources"])
    requests = cast("dict[str, object]", resources["requests"])
    limits = cast("dict[str, object]", resources["limits"])
    assert "cpu" in requests
    assert "memory" in requests
    assert "cpu" in limits
    assert "memory" in limits
