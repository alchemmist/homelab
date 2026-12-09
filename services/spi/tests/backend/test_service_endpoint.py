"""Contracts for the pinned SPI service endpoint enrollment workflow."""

import copy
import importlib.util
import json
import unittest
from pathlib import Path
from typing import cast, override

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "service_endpoint", ROOT / "integrations/n8n/service_endpoint.py"
)
if spec is None or spec.loader is None:
    failure = "service endpoint module missing for test"
    raise SystemExit(failure)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class ServiceEndpointTests(unittest.TestCase):
    """Check the native service identity and workflow source contracts."""

    @override
    def setUp(self) -> None:
        """Load the pinned contract and build the matching service fixture."""
        self.c: dict[str, object] = json.loads(module.CONTRACT.read_text())
        self.s: dict[str, object] = {
            "metadata": {k: self.c[k] for k in ("namespace", "name", "uid")},
            "spec": {
                "clusterIP": self.c["cluster_ip"],
                "selector": self.c["selector"],
                "type": "ClusterIP",
                "ports": [{"name": "http", "port": 8080, "targetPort": "http", "protocol": "TCP"}],
            },
        }

    def test_native_service_identity_and_source_workflow(self) -> None:
        """The pinned identity passes and the source workflow validates."""
        base = module.validate_service(self.s)
        assert base == "http://spi-triage.automation.svc.cluster.local:8080"
        assert module.validate_workflow(
            json.loads((ROOT / "integrations/n8n/triage-workflow.json").read_text()), base
        )

    def test_changed_uid_vip_selector_port_and_service_type_fail_closed(self) -> None:
        """Any drift from the pinned identity refuses enrollment."""
        for where, key, value in [
            ("metadata", "uid", "other"),
            ("spec", "clusterIP", "10.43.1.2"),
            ("spec", "selector", {"app": "other"}),
            ("spec", "type", "ExternalName"),
            ("spec", "ports", []),
        ]:
            s = copy.deepcopy(self.s)
            cast("dict[str, object]", s[where])[key] = value
            with pytest.raises(ValueError, match="SPI_SERVICE_IDENTITY_MISMATCH"):
                module.validate_service(s)

    def test_non_service_address_cannot_be_enrolled(self) -> None:
        """Only the exact VIP cluster address can be enrolled."""
        for ip in ("127.0.0.1", "10.42.1.2", "109.173.40.247"):
            c = {**self.c, "cluster_ip": ip}
            with pytest.raises(ValueError, match="SPI_SERVICE_IDENTITY_MISMATCH"):
                module.validate_service(self.s, c)

    def test_generic_post_retry_stays_disabled(self) -> None:
        """Generic node retries stay disabled in the reviewed workflow."""
        w = json.loads((ROOT / "integrations/n8n/triage-workflow.json").read_text())
        n = next(n for n in w["nodes"] if n["name"] == "Analyze Incident")
        n["retryOnFail"] = True
        with pytest.raises(ValueError, match="SPI_ENDPOINT_CONTRACT_MISMATCH"):
            module.validate_workflow(w, "http://spi-triage.automation.svc.cluster.local:8080")
