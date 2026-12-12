"""Tests for the OpenTelemetry real-source canary."""

import importlib.util
import unittest
from pathlib import Path
from typing import cast

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "real_canary", ROOT / "ansible/scripts/otel-real-source-canary.py"
)
assert SPEC is not None
assert SPEC.loader is not None
CANARY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CANARY)


class RealSourceCanaryTests(unittest.TestCase):
    """Verify real-source canary discovery uses private files only."""

    def test_source_assets_and_discovery_use_private_files(self) -> None:
        """Source assets and discovery use private files."""
        original: dict[str, object] = {
            "authorization": {"credentials_file": "/etc/otel/source-auth/ns/name/key"},
            "kubernetes_sd_configs": [{"role": "endpoints"}],
            "replacement": "$$1",
        }
        result = cast(
            "dict[str, object]",
            CANARY.rewrite_assets(
                original,
                {"/etc/otel/source-auth/ns/name/key": "/private/credential"},
                Path("/private/kubeconfig"),
            ),
        )
        authorization = cast("dict[str, object]", result["authorization"])
        assert authorization["credentials_file"] == "/private/credential"
        discovery = cast("list[dict[str, object]]", result["kubernetes_sd_configs"])
        assert discovery[0]["kubeconfig_file"] == "/private/kubeconfig"
        assert result["replacement"] == "$$1"
        original_discovery = cast("list[dict[str, object]]", original["kubernetes_sd_configs"])
        assert "kubeconfig_file" not in original_discovery[0]

    def test_existing_discovery_auth_is_never_silently_replaced(self) -> None:
        """Existing discovery auth is never silently replaced."""
        with pytest.raises(ValueError, match="explicit review"):
            CANARY.rewrite_assets(
                {"kubernetes_sd_configs": [{"api_server": "https://other"}]},
                {},
                Path("/private/kubeconfig"),
            )

    def test_expected_target_identity_covers_every_label(self) -> None:
        """Expected target identity covers every label."""
        labels = {"job": "source", "instance": "node", "namespace": "test"}
        item: dict[str, object] = {
            "scrapePool": "owned",
            "health": "up",
            "labels": labels,
        }
        expected = CANARY.expected_targets({"activeTargets": [item]}, {"owned"})
        assert expected == {CANARY.fingerprint({**labels, "__name__": "up"})}
        with pytest.raises(ValueError, match="Duplicate source target label sets"):
            CANARY.expected_targets({"activeTargets": [item, item]}, {"owned"})
        with pytest.raises(ValueError, match="must be healthy"):
            CANARY.expected_targets({"activeTargets": [{**item, "health": "down"}]}, {"owned"})

    def test_cleanup_refuses_non_canary_workspaces(self) -> None:
        """Cleanup refuses non canary workspaces."""
        with pytest.raises(ValueError, match="owned private canary workspace"):
            CANARY.cleanup_workspace(Path("/var/lib/prometheus/production-history"))
