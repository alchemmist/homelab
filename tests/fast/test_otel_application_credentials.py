"""Tests for OpenTelemetry application credential handling."""

import base64
import copy
import importlib.util
import json
import types
import unittest
from pathlib import Path
from typing import cast

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


def load(name: str) -> types.ModuleType:
    """Test behavior for load."""
    spec = importlib.util.spec_from_file_location(
        name.replace("-", "_"), ROOT / "scripts" / (name + ".py")
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ApplicationCredentialTests(unittest.TestCase):
    """Verify mirrored application TLS credential selection rules."""

    def test_cross_namespace_or_ca_key_mirror_is_rejected(self) -> None:
        """Cross-namespace or CA-key mirrors are rejected."""
        module = load("otel-application-credentials")
        assert module.TRACE_GATEWAY_HOST == (
            "otel-trace-gateway.cattle-monitoring-system.svc.cluster.local"
        )
        good = {
            "application": "litellm",
            "namespace": "llm",
            "secret": "otel-app-tls-litellm",
        }
        module.validate_destination(good)
        for field, value in [
            ("namespace", "cattle-monitoring-system"),
            ("secret", "otel-root-ca"),
            ("application", "unknown"),
        ]:
            bad = {**good, field: value}
            with pytest.raises(ValueError, match="Unexpected application leaf destination"):
                module.validate_destination(bad)

    def test_unrelated_workload_cannot_be_reloaded(self) -> None:
        """Unrelated workloads cannot trigger a reload."""
        module = load("otel-application-credentials")
        with pytest.raises(ValueError, match="Unexpected application reload target"):
            module.validate_destination(
                {
                    "application": "litellm",
                    "namespace": "llm",
                    "secret": "otel-app-tls-litellm",
                    "reloadDeployments": ["vllm"],
                }
            )

    def test_rendered_mirror_code_matches_maintained_source(self) -> None:
        """The rendered mirror code matches the maintained source."""
        resources = list(
            yaml.safe_load_all(
                (ROOT / "deploy/monitoring/otel-application-credentials.yaml").read_text()
            )
        )
        config = next(resource for resource in resources if resource["kind"] == "ConfigMap")
        assert (
            config["data"]["mirror.py"]
            == (ROOT / "scripts/otel-application-credentials.py").read_text()
        )
        reloads = {"lms": ["lms"], "wishlist": ["wishlist"], "monori": ["monori-sync"]}
        destinations = json.loads(config["data"]["destinations.json"])
        module = load("otel-application-credentials")
        assert {entry["application"] for entry in destinations} == set(module.DESTINATIONS)
        for destination in destinations:
            module.validate_destination(destination)
            assert destination["reloadDeployments"] == reloads.get(destination["application"], [])
        for role in (resource for resource in resources if resource["kind"] == "Role"):
            for rule in role["rules"]:
                assert rule["resources"] in [["secrets"], ["deployments"]]
                assert set(rule["verbs"]) == {"get", "patch"}
                assert rule["resourceNames"]
                namespace = role["metadata"]["namespace"]
                if rule["resources"] == ["secrets"]:
                    assert all(name.startswith("otel-app-tls-") for name in rule["resourceNames"])
                    if namespace == "monori":
                        assert rule["resourceNames"] == ["otel-app-tls-monori"]
                else:
                    assert rule["resourceNames"] == reloads[namespace]

    def test_sdk_scope_matches_service_dns_not_the_receiver_bind(self) -> None:
        """Keep the shared client contract aligned with both defaults and SDK overlays."""
        monitoring = ROOT / "deploy/monitoring"
        scope = json.loads((monitoring / "otel-application-scope.json").read_text())
        endpoint = scope["sharedNativeHttpTransport"]["endpoint"]
        assert endpoint == (
            "https://otel-application-ingress.cattle-monitoring-system.svc.cluster.local:44318/v1/traces"
        )
        for path, section, field in (
            ("charts/lms/values.yaml", "tracing", "endpoint"),
            ("deploy/lms/values.yaml", "tracing", "endpoint"),
            ("charts/monori/values.yaml", "observability", "tracesEndpoint"),
            ("charts/wishlist/values.yaml", "observability", "tracesEndpoint"),
            ("charts/vllm/values.yaml", "otel", "endpoint"),
        ):
            assert yaml.safe_load((ROOT / path).read_text())[section][field] == endpoint
        for app in ("open-webui", "vllm"):
            values = yaml.safe_load((monitoring / f"otel-{app}-sdk-values.yaml").read_text())
            env = values["otel"]["environment"]
            assert env["OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"] == endpoint
            assert env["OTEL_EXPORTER_OTLP_INSECURE"] == "false"

    def test_native_ingress_has_no_second_sampler_or_other_signal_owner(self) -> None:
        """The native ingress has no second sampler or other signal owner."""
        config = yaml.safe_load(
            (ROOT / "deploy/monitoring/otel/application-ingress.yaml").read_text()
        )
        assert set(config["service"]["pipelines"]) == {"traces"}
        assert "tail_sampling" not in config["processors"]
        assert config["exporters"]["otlp/global-sampler"]["endpoint"] == (
            "otel-trace-gateway.cattle-monitoring-system.svc.cluster.local:44317"
        )
        assert (
            config["exporters"]["otlp/global-sampler"]["sending_queue"]["queue_size"]
            == 64 * 1024**2
        )
        protocol = config["receivers"]["otlp"]["protocols"]
        assert set(protocol) == {"http"}
        assert protocol["http"]["endpoint"] == "10.250.0.3:44318"
        assert "client_ca_file" in protocol["http"]["tls"]
        assert "insecure" not in str(config).lower()

    def test_privacy_is_identical_and_runs_before_persistent_export_queue(self) -> None:
        """Privacy is identical and runs before the persistent export queue."""
        config = yaml.safe_load(
            (ROOT / "deploy/monitoring/otel/application-ingress.yaml").read_text()
        )
        gateway = yaml.safe_load((ROOT / "deploy/monitoring/otel/trace-gateway.yaml").read_text())
        assert (
            config["processors"]["transform/privacy"] == gateway["processors"]["transform/privacy"]
        )
        assert config["service"]["pipelines"]["traces"]["processors"] == [
            "memory_limiter",
            "transform/privacy",
            "batch",
        ]

    def test_backend_sdk_proof_requires_child_and_negative_content_test(self) -> None:
        """Backend SDK proof requires a child span and a negative content test."""
        module = load("otel-application-trace-verify")
        trace_id = "ab" * 16
        parent_id = "cd" * 8
        document: dict[str, object] = {
            "resourceSpans": [
                {
                    "resource": {
                        "attributes": [
                            {
                                "key": "service.name",
                                "value": {"stringValue": "homelab-litellm-sdk-canary"},
                            }
                        ]
                    },
                    "scopeSpans": [
                        {
                            "spans": [
                                {
                                    "traceId": trace_id,
                                    "spanId": parent_id,
                                    "name": "homelab.synthetic.litellm-sdk-validation",
                                },
                                {
                                    "traceId": trace_id,
                                    "spanId": "ef" * 8,
                                    "parentSpanId": parent_id,
                                    "name": "litellm_request",
                                },
                            ]
                        }
                    ],
                }
            ]
        }

        def document_spans(source: dict[str, object]) -> list[dict[str, object]]:
            resource_spans = cast("list[dict[str, object]]", source["resourceSpans"])
            scope_spans = cast("list[dict[str, object]]", resource_spans[0]["scopeSpans"])
            return cast("list[dict[str, object]]", scope_spans[0]["spans"])

        proof = module.summarize(document, trace_id, parent_id)
        assert cast("dict[str, object]", proof)["success"]
        assert not cast("dict[str, object]", proof)["productionApplicationSdkCoverageVerified"]
        bad = copy.deepcopy(document)
        document_spans(bad)[1]["prompt"] = "OTEL_CANARY_PRIVATE_CONTENT_MUST_NOT_BE_CAPTURED"
        assert not module.summarize(bad, trace_id, parent_id)["success"]
        no_child = copy.deepcopy(document)
        document_spans(no_child).pop()
        assert not module.summarize(no_child, trace_id, parent_id)["success"]
        for span in document_spans(document):
            for key in ["traceId", "spanId", "parentSpanId"]:
                if key in span:
                    encoded = base64.b64encode(bytes.fromhex(cast("str", span[key])))
                    span[key] = encoded.decode()
        assert cast("dict[str, object]", module.summarize(document, trace_id, parent_id))["success"]


def test_api_credential_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    renderer = load("monori-api-credentials")
    monkeypatch.setenv("OTEL_MIRROR_SCOPE", "monori-api")
    mirror = load("otel-application-credentials")
    assert mirror.DESTINATIONS == {"monori-api": "monori"}
    items = renderer.resources()
    assert len(items) == 8
    for item in items:
        if item["kind"] == "Certificate":
            assert item["spec"]["secretName"] == renderer.LEAF
            assert item["spec"]["commonName"] == "otel-app-monori-api"
            continue
        assert item["metadata"]["name"] == renderer.NAME
        if item["kind"] == "Role":
            (rule,) = item["rules"]
            assert rule["resources"] == ["secrets"]
            assert rule["resourceNames"] == [renderer.LEAF]
            assert rule["verbs"] == (
                ["get"] if item["metadata"]["namespace"] == renderer.SOURCE else ["get", "patch"]
            )
        if item["kind"] == "RoleBinding":
            assert item["subjects"][0]["name"] == renderer.NAME
            assert item["roleRef"]["name"] == renderer.NAME
        if item["kind"] == "ConfigMap":
            (destination,) = json.loads(item["data"]["destinations.json"])
            mirror.validate_destination(destination)
            with pytest.raises(ValueError, match="reload target"):
                mirror.validate_destination({**destination, "reloadDeployments": ["monori-back"]})
        if item["kind"] == "CronJob":
            pod = item["spec"]["jobTemplate"]["spec"]["template"]["spec"]
            assert pod["serviceAccountName"] == renderer.NAME
            assert pod["volumes"][0]["configMap"]["name"] == renderer.NAME
            assert pod["containers"][0]["env"] == [
                {"name": "OTEL_MIRROR_SCOPE", "value": "monori-api"}
            ]


def test_api_mirror_uses_named_entries() -> None:
    renderer = load("monori-api-credentials")
    shared = ROOT / "deploy/monitoring/otel-application-credentials.yaml"
    job = next(item for item in yaml.safe_load_all(shared.read_text()) if item["kind"] == "CronJob")
    pod = job["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    pod["volumes"].reverse()
    existing = {"name": "EXISTING", "value": "keep"}
    pod["containers"][0]["env"] = [existing, {"name": "OTEL_MIRROR_SCOPE", "value": "old"}]
    pod["containers"].insert(0, {"name": "sidecar"})
    renderer.scope(job)
    assert pod["volumes"][-1]["configMap"]["name"] == renderer.NAME
    assert pod["containers"][0] == {"name": "sidecar"}
    assert pod["containers"][1]["env"] == [
        existing,
        {"name": "OTEL_MIRROR_SCOPE", "value": "monori-api"},
    ]
