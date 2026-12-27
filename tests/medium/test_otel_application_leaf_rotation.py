"""Application client-leaf renewal preserves the certificate and public material only."""

import base64
import copy
import importlib.util
import subprocess
import types
import unittest
from pathlib import Path
from typing import TypedDict, cast
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[2]


class Condition(TypedDict, total=False):
    """Condition entries of a cert-manager Certificate document."""

    type: str
    status: str
    reason: str
    observedGeneration: int


class CertificateStatus(TypedDict):
    """Status section of a cert-manager Certificate document."""

    conditions: list[Condition]


class Certificate(TypedDict):
    """cert-manager Certificate shape the renewal script inspects."""

    metadata: dict[str, object]
    spec: dict[str, object]
    status: CertificateStatus


ERROR_MESSAGES = {
    "wrong-name": "Only the selected dedicated application client leaf is in this exercise",
    "wrong-namespace": "Only the selected dedicated application client leaf is in this exercise",
    "unready": "Certificate is not ready before exercise",
    "already-issuing": "Existing issuance must complete; never overlap requests",
}


def load() -> types.ModuleType:
    """Load the leaf-rotation script under its reviewed test name."""
    spec = importlib.util.spec_from_file_location(
        "leaf_rotation", ROOT / "scripts/otel-application-leaf-rotation.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class LeafRotationTests(unittest.TestCase):
    """Manual renewal keeps the existing spec and refuses private material."""

    def certificate(self) -> Certificate:
        """Build the reviewed LiteLLM leaf certificate fixture."""
        return {
            "metadata": {
                "name": "otel-app-tls-litellm",
                "namespace": "cattle-monitoring-system",
                "generation": 1,
            },
            "spec": {"duration": "2160h"},
            "status": {"conditions": [{"type": "Ready", "status": "True"}]},
        }

    def test_native_manual_renewal_preserves_existing_conditions_and_spec(self) -> None:
        """Verify manual renewal appends Issuing without mutating the certificate."""
        module = load()
        before = self.certificate()
        untouched = copy.deepcopy(before)
        conditions = module.renewal_conditions(before)
        assert before == untouched
        assert conditions[0] == before["status"]["conditions"][0]
        assert conditions[1]["type"] == "Issuing"
        assert conditions[1]["reason"] == "ManuallyTriggered"
        assert conditions[1]["observedGeneration"] == 1

    def test_wrong_identity_unready_and_overlapping_issuance_are_rejected(self) -> None:
        """Verify identity, readiness, and overlapping issuance each fail closed."""
        module = load()
        for kind in ["wrong-name", "wrong-namespace", "unready", "already-issuing"]:
            cert = self.certificate()
            if kind == "wrong-name":
                cert["metadata"]["name"] = "otel-root-ca"
            if kind == "wrong-namespace":
                cert["metadata"]["namespace"] = "llm"
            if kind == "unready":
                cert["status"]["conditions"][0]["status"] = "False"
            if kind == "already-issuing":
                cert["status"]["conditions"].append({"type": "Issuing", "status": "True"})
            with pytest.raises(ValueError, match=ERROR_MESSAGES[kind]):
                module.renewal_conditions(cert)

    def test_inspection_selects_only_public_pem_not_private_key(self) -> None:
        """Verify inspection requests only the public certificate template."""
        module = load()
        calls = []

        def kube(*query: object) -> dict[str, str]:
            calls.append(query)
            return {
                "certificatePemBase64": base64.b64encode(
                    b"-----BEGIN CERTIFICATE-----\nsynthetic\n-----END CERTIFICATE-----"
                ).decode()
            }

        response = subprocess.CompletedProcess(
            [],
            0,
            b"-----BEGIN PUBLIC KEY-----\nsynthetic\n-----END PUBLIC KEY-----",
            b"",
        )
        with patch.object(module.subprocess, "run", return_value=response):
            identity = module.public_certificate_identity(kube, "llm")
        expected_sha256_length = 64
        assert len(identity["publicKeySHA256"]) == expected_sha256_length
        kube_query = cast("str", calls[0][-1])
        assert "tls.crt" in kube_query
        assert "tls.key" not in kube_query
        assert kube_query.startswith("go-template=")

    def test_explicit_vllm_identity_and_default_litellm_are_separate(self) -> None:
        """Verify vLLM and LiteLLM leaves stay distinct and unknown names fail."""
        module = load()
        cert = self.certificate()
        cert["metadata"]["name"] = "otel-app-tls-vllm"
        assert module.renewal_conditions(cert, "vllm")[-1]["type"] == "Issuing"
        with pytest.raises(ValueError, match="selected dedicated application client leaf"):
            module.renewal_conditions(cert)
        with pytest.raises(ValueError, match="explicitly allowed application client leaves"):
            module.leaf_name("otel-root-ca")
        assert module.leaf_name("litellm") == "otel-app-tls-litellm"

    def test_private_key_is_never_accepted_as_public_certificate(self) -> None:
        """Verify a private key payload is rejected before it is treated as public."""
        module = load()
        with pytest.raises(ValueError, match="public certificate"):
            module.public_certificate_identity(
                lambda *_: {
                    "certificatePemBase64": base64.b64encode(
                        b"-----BEGIN PRIVATE KEY-----"
                    ).decode()
                },
                "llm",
            )
