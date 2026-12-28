"""Regression checks for Argo's offline Helm render of Harbor."""

import json
import subprocess
import unittest
from pathlib import Path

import yaml

from ci.quality.closed_root_backend import entries, view
from ci.quality.native_values import harbor_values

ROOT = Path(__file__).resolve().parents[2]


class HarborGitopsRuntimeTests(unittest.TestCase):
    """Render the Harbor gitops charts and inspect the produced runtime."""

    def render(self) -> str:
        """Render the committed Harbor chart offline."""
        return subprocess.check_output(
            [
                "helm",
                "template",
                "harbor",
                "charts/harbor",
                "-n",
                "harbor",
                "-f",
                "-",
            ],
            cwd=ROOT,
            input=json.dumps(harbor_values(ROOT)),
            text=True,
        )

    def test_two_offline_renders_are_identical(self) -> None:
        """Render twice and require byte-identical output."""
        assert self.render() == self.render()

    def test_runtime_credentials_not_generated(self) -> None:
        """Render only the deterministic Trivy config secret and no runtime keys.

        Trivy's connection config is deterministic, not a
        generated runtime key.
        """
        resources = list(yaml.safe_load_all(self.render()))
        secrets = {r["metadata"]["name"] for r in resources if r and r["kind"] == "Secret"}
        assert secrets == {"harbor-trivy"}

    def test_home_ingress_disables_request_body_deadline_preserving_arguments(
        self,
    ) -> None:
        """Keep zero read timeouts arg-safe in the edge role."""
        role = (ROOT / "ansible/roles/home_ingress_ha/tasks/traefik.yml").read_text()
        for entrypoint in ("websecure", "web"):
            assert f"--entryPoints.{entrypoint}.transport.respondingTimeouts.readTimeout=0s" in role
        assert ".additionalArguments | default([])" in role
        assert "union([" in role

    def test_maintenance_policy_never_deletes_artifacts_or_tags(self) -> None:
        """Keep garbage collection scheduled but never destructive."""
        policy = json.loads((ROOT / "deploy/platform/harbor/maintenance-policy.json").read_text())
        assert policy["gc"]["schedule"] == {"type": "Weekly", "cron": "0 0 3 * * 0"}
        assert policy["gc"]["parameters"]["delete_untagged"] is False
        assert policy["gc"]["parameters"]["delete_tag"] is False
        assert policy["gc"]["parameters"]["workers"] == 1
        assert policy["projects"]["homelab"]["auto_scan"] == "true"

    def test_oidc_config_uses_existing_secret(self) -> None:
        """Source the Authentik OIDC overwrite from the existing secret."""
        values = harbor_values(ROOT)
        core = view(values["core"])
        env_vars = map(view, entries(core["extraEnvVars"]))
        env = next(item for item in env_vars if item["name"] == "CONFIG_OVERWRITE_JSON")
        assert "value" not in env
        assert view(env["valueFrom"])["secretKeyRef"] == {
            "name": "socrat-authentik-harbor",
            "key": "config-json",
        }
        assert values["externallyManagedRuntimeSecrets"]
        trivy = view(values["trivy"])
        assert trivy["enabled"]
        assert view(view(trivy["resources"])["limits"])["memory"] == "1Gi"


if __name__ == "__main__":
    unittest.main()
