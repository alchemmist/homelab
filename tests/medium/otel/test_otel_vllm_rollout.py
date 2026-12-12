"""Tests for the OpenTelemetry vLLM rollout."""

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]


def module() -> ModuleType:
    """Test behavior for module."""
    spec = importlib.util.spec_from_file_location(
        "vllm_rollout", ROOT / "ansible/scripts/otel-vllm-sdk-rollout.py"
    )
    assert spec is not None
    assert spec.loader is not None
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


class VllmRolloutTests(unittest.TestCase):
    """Validate the vLLM rollout tracing flag changes."""

    def test_only_native_trace_flag_added_model_args_unmodified(self) -> None:
        """Only native trace flag added model args unmodified."""
        helper = module()
        original = [
            "model",
            "--max-model-len",
            "114688",
            "--gpu-memory-utilization",
            ".95",
        ]
        updated = helper.trace_arguments(original)
        assert updated[:-2] == original
        assert helper.trace_arguments(updated) == updated
        expected_arg_count = 5
        assert len(original) == expected_arg_count
        for args in [
            ["model", "--otlp-traces-endpoint=http://public"],
            ["model", "--otlp-traces-endpoint", "grpc://insecure"],
        ]:
            with pytest.raises(ValueError, match="refuse overwrite"):
                helper.trace_arguments(args)

    def test_exact_mtls_protocol_always_on_no_duplicate_signals(self) -> None:
        """Exact mtls protocol always on no duplicate signals."""
        env = module().sdk_environment()
        assert env["OTEL_EXPORTER_OTLP_TRACES_PROTOCOL"] == "http/protobuf"
        assert env["OTEL_EXPORTER_OTLP_INSECURE"] == "false"
        assert env["OTEL_TRACES_SAMPLER"] == "always_on"
        assert env["OTEL_METRICS_EXPORTER"] == "none"
        assert env["OTEL_LOGS_EXPORTER"] == "none"
        assert env["OTEL_EXPORTER_OTLP_HEADERS"] == "Connection=close"

    def test_maintained_overlay_matches_exact_guard_sources_and_environment(
        self,
    ) -> None:
        """Maintained overlay matches exact guard sources and environment."""
        helper = module()
        overlay = yaml.safe_load(
            (ROOT / "deploy/monitoring/otel-vllm-sdk-values.yaml").read_text()
        )["otel"]
        assert overlay["sourceConfigMap"] == helper.source_configmap_name()
        assert overlay["endpoint"] == helper.ENDPOINT
        assert overlay["endpoint"] == (
            "https://otel-application-ingress.cattle-monitoring-system.svc.cluster.local:44318"
            "/v1/traces"
        )
        assert overlay["environment"] == helper.sdk_environment()

    def test_sitecustomize_refuses_startup_without_dumping_failure_payload(
        self,
    ) -> None:
        """Sitecustomize refuses startup without dumping failure payload."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "sitecustomize.py").write_text(
                (ROOT / "deploy/monitoring/otel/vllm-sitecustomize.py").read_text()
            )
            (path / "source_privacy.py").write_text(
                "raise RuntimeError('synthetic-private-credential')\n"
            )
            env = dict(os.environ, PYTHONPATH=directory)
            result = subprocess.run(
                [sys.executable, "-c", "print('UNSAFE_APPLICATION_STARTED')"],
                env=env,
                text=True,
                capture_output=True,
                timeout=10,
                check=False,
            )
            config_error_exit = 78
            assert result.returncode == config_error_exit
            assert "synthetic-private-credential" not in result.stderr
            assert "UNSAFE_APPLICATION_STARTED" not in result.stdout


def test_healthy_baseline_reads_workload_status() -> None:
    helper = module()
    runtime = {"image": "test@sha256:abc"}
    spec = {"replicas": 1, "status": {"availableReplicas": 1}}
    helper.require_healthy_baseline(
        {"spec": spec, "status": {"availableReplicas": 1}}, runtime, {"installedRuntime": runtime}
    )
    with pytest.raises(ValueError, match="healthy original GPU replica"):
        helper.require_healthy_baseline({"spec": spec}, runtime, {"installedRuntime": runtime})
