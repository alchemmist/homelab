"""Deploy doctor must see only non-optional injected and pull dependencies."""

import runpy
from pathlib import Path

requirements = runpy.run_path(
    str(Path(__file__).resolve().parents[2] / "scripts/deploy-doctor.py")
)["requirements"]


def test_init_and_pull_dependencies_without_optional_or_literal_values() -> None:
    """Collect only non-optional secret refs and image pull secrets."""
    env = [
        {
            "name": "A",
            "valueFrom": {"secretKeyRef": {"name": "creds", "key": "password"}},
        },
        {
            "name": "B",
            "valueFrom": {"secretKeyRef": {"name": "ignored", "key": "b", "optional": True}},
        },
        {"name": "C", "value": "literal"},
    ]
    pod = {
        "containers": [{}],
        "initContainers": [{"env": env}],
        "imagePullSecrets": [{"name": "pull"}],
    }
    assert requirements([{"spec": {"template": {"spec": pod}}}]) == [
        ("secret", "creds", "password"),
        ("secret", "pull", ".dockerconfigjson"),
    ]
