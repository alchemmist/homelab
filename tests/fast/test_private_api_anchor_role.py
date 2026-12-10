"""Pin the unbound diagnostic Role to the anchor adapter's two API operations."""

from pathlib import Path

import yaml

ROLE = (
    Path(__file__).resolve().parents[1] / "fixtures/private-api/anchor-writer/role.yaml"
)


def test_exact_unbound_writer_role() -> None:
    """The Role grants exactly get/patch on the trial authorization ConfigMap."""
    assert list(yaml.safe_load_all(ROLE.read_text())) == [
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "Role",
            "metadata": {
                "name": "private-api-anchor-writer-trial",
                "namespace": "default",
            },
            "rules": [
                {
                    "apiGroups": [""],
                    "resources": ["configmaps"],
                    "resourceNames": ["private-api-publication-trial-authz"],
                    "verbs": ["get", "patch"],
                }
            ],
        }
    ]
