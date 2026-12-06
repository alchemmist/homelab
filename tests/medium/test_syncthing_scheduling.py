"""Offline scheduling contracts for the Syncthing chart's private GUI."""

import importlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    import types

try:
    yaml: "types.ModuleType | None" = importlib.import_module("yaml")
except ImportError:
    yaml = None


ROOT = Path(__file__).resolve().parents[2]
HELM = cast("str", os.environ.get("HELM_BIN") or shutil.which("helm"))
GUI_CONTAINER_PORT = 8384


def _g(payload: object) -> "dict[str, object]":
    """Narrow one rendered manifest fragment to a mapping."""
    if not isinstance(payload, dict):
        failure = f"expected a mapping, got {type(payload).__name__}"
        raise TypeError(failure)
    return cast("dict[str, object]", payload)


def _l(payload: object) -> "list[object]":
    """Narrow one rendered manifest fragment to a list."""
    if not isinstance(payload, list):
        failure = f"expected a list, got {type(payload).__name__}"
        raise TypeError(failure)
    return cast("list[object]", payload)


def _syncthing_deployment(resources: "list[dict[str, object]]") -> "dict[str, object]":
    """Return the syncthing Deployment manifest from one rendered set."""
    return next(
        item
        for item in resources
        if item["kind"] == "Deployment" and _g(item["metadata"])["name"] == "syncthing"
    )


def _pod_spec(deployment: "dict[str, object]") -> "dict[str, object]":
    """Return the pod spec block of one rendered Deployment."""
    template = _g(_g(deployment["spec"])["template"])
    return _g(template["spec"])


@unittest.skipUnless(HELM and yaml, "Helm and PyYAML are required")
class SyncthingSchedulingTests(unittest.TestCase):
    """Render the local chart and keep node eligibility tied to sidecar config."""

    def render(self, overrides: "dict[str, object]") -> subprocess.CompletedProcess[str]:
        """Render the chart with one override document applied."""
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
                check=False,
            )

    def resources(self, overrides: "dict[str, object]") -> "list[dict[str, object]]":
        """Return all rendered manifests for one override document."""
        result = self.render(overrides)
        assert result.returncode == 0, result.stderr
        if yaml is None:
            failure = "PyYAML required"
            raise AssertionError(failure)
        documents = [item for item in yaml.safe_load_all(result.stdout) if isinstance(item, dict)]
        return cast("list[dict[str, object]]", documents)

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
        pod = _pod_spec(_syncthing_deployment(resources))
        assert _g(pod)["nodeSelector"] == {
            "homelab.io/storage": "true",
            "kubernetes.io/hostname": "socrat-0",
        }
        assert "affinity" not in _g(pod)

    def test_syncthing_has_listener_probes_without_service_account_tokens(self) -> None:
        """Probe Syncthing's unauthenticated health endpoint on its named GUI port."""
        resources = self.resources({})
        pod = _pod_spec(_syncthing_deployment(resources))
        assert _g(pod)["automountServiceAccountToken"] is False
        containers = _l(_g(pod)["containers"])
        syncthing = next(
            container for container in containers if _g(container)["name"] == "syncthing"
        )
        for probe_name in ("livenessProbe", "readinessProbe"):
            probe = _g(_g(_g(syncthing)[probe_name])["httpGet"])
            assert probe["path"] == "/rest/noauth/health"
            assert probe["port"] == "gui"
        ports = _l(_g(syncthing)["ports"])
        gui = next(port for port in ports if _g(port)["name"] == "gui")
        assert _g(gui)["containerPort"] == GUI_CONTAINER_PORT

    def test_public_gui_does_not_require_private_node_configuration(self) -> None:
        """Leave affinity unset when the private GUI is disabled."""
        resources = self.resources({"privateGui": {"enabled": False, "nodes": []}})
        pod = _pod_spec(_syncthing_deployment(resources))
        assert "affinity" not in _g(pod)

    def test_private_gui_is_retired(self) -> None:
        result = self.render({"privateGui": {"enabled": True}})
        assert result.returncode != 0
        assert "numbered private GUI retired" in result.stderr
