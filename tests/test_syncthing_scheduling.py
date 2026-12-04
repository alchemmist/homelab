"""Offline scheduling contracts for the Syncthing chart's private GUI."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

try:
    import yaml
except ImportError:
    yaml = None


ROOT = Path(__file__).resolve().parents[1]
HELM = os.environ.get("HELM_BIN") or shutil.which("helm")


@unittest.skipUnless(HELM and yaml, "Helm and PyYAML are required")
class SyncthingSchedulingTests(unittest.TestCase):
    """Render the local chart and keep node eligibility tied to sidecar config."""

    def render(self, overrides) -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as directory:
            values = Path(directory) / "values.json"
            values.write_text(
                json.dumps(
                    {
                        **overrides,
                    }
                )
            )
            return subprocess.run(
                [
                    HELM,
                    "template",
                    "syncthing",
                    str(ROOT / "charts/syncthing"),
                    "-f",
                    str(values),
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )

    def resources(self, overrides) -> list[dict[str, object]]:
        result = self.render(overrides)
        assert result.returncode == 0, result.stderr
        return [item for item in yaml.safe_load_all(result.stdout) if item]

    def test_explicit_node_selector_remains_an_additional_constraint(self) -> None:
        """Keep an explicit node selector beside the required node affinity."""
        resources = self.resources(
            {
                "nodeSelector": {
                    "homelab.io/storage": "true",
                    "kubernetes.io/hostname": "socrat-0",
                }
            }
        )
        pod = next(
            item
            for item in resources
            if item["kind"] == "Deployment" and item["metadata"]["name"] == "syncthing"
        )["spec"]["template"]["spec"]
        assert pod["nodeSelector"] == {
            "homelab.io/storage": "true",
            "kubernetes.io/hostname": "socrat-0",
        }
        assert "affinity" not in pod

    def test_syncthing_has_listener_probes_without_service_account_tokens(self) -> None:
        """Probe Syncthing's unauthenticated health endpoint on its named GUI port."""
        resources = self.resources({})
        pod = next(
            item
            for item in resources
            if item["kind"] == "Deployment" and item["metadata"]["name"] == "syncthing"
        )["spec"]["template"]["spec"]
        assert pod["automountServiceAccountToken"] is False
        syncthing = next(
            container for container in pod["containers"] if container["name"] == "syncthing"
        )
        for probe_name in ("livenessProbe", "readinessProbe"):
            probe = syncthing[probe_name]["httpGet"]
            assert probe["path"] == "/rest/noauth/health"
            assert probe["port"] == "gui"
        gui = next(port for port in syncthing["ports"] if port["name"] == "gui")
        assert gui["containerPort"] == 8384

    def test_public_gui_does_not_require_private_node_configuration(self) -> None:
        """Leave affinity unset when the private GUI is disabled."""
        resources = self.resources({"privateGui": {"enabled": False, "nodes": []}})
        pod = next(
            item
            for item in resources
            if item["kind"] == "Deployment" and item["metadata"]["name"] == "syncthing"
        )["spec"]["template"]["spec"]
        assert "affinity" not in pod

    def test_private_gui_is_retired(self) -> None:
        result = self.render({"privateGui": {"enabled": True}})
        assert result.returncode != 0 and "numbered private GUI retired" in result.stderr
