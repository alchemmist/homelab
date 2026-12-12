"""Fenced native Open WebUI HTTP-only SDK rollout after source/renewal proofs.

No DB/model/image/auth/metrics-owner changes, no concurrent SQLite replicas.
Keeps Recreate strategy and extends graceful request drain; never force kills.
"""

import argparse
import hashlib
import importlib.util
import json
import os
import time
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "bootstrap", ROOT / "scripts/otel-production-bootstrap.py"
)
if SPEC is None or SPEC.loader is None:
    msg = "cannot locate the bootstrap helper module"
    raise ValueError(msg)
BOOTSTRAP = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BOOTSTRAP)
ENDPOINT = (
    "https://otel-application-ingress.cattle-monitoring-system.svc.cluster.local:44318/v1/traces"
)
RENEWAL_BACKEND_GATES = 2
DRAIN_GRACE_SECONDS = 7200


def _g(value: object) -> "dict[str, object]":
    """Narrow one decoded JSON value to its mapping."""
    return cast("dict[str, object]", value)


def _l(value: object) -> "list[object]":
    """Narrow one decoded JSON value to its list."""
    return cast("list[object]", value)


def source_data() -> "dict[str, str]":
    """Return the exact sources shipped through the immutable bootstrap ConfigMap."""
    return {
        "source_privacy.py": (ROOT / "scripts/otel-sdk-source-privacy.py").read_text(),
        "open_webui_source_profile.py": (
            ROOT / "scripts/otel-open-webui-source-profile.py"
        ).read_text(),
        "sitecustomize.py": (
            ROOT / "deploy/monitoring/otel/open-webui-sitecustomize.py"
        ).read_text(),
    }


def source_configmap_name() -> str:
    """Derive the content-addressed name of the bootstrap source ConfigMap."""
    return (
        "open-webui-otel-source-"
        + hashlib.sha256(json.dumps(source_data(), sort_keys=True).encode()).hexdigest()[:16]
    )


def sdk_environment() -> "dict[str, str]":
    """Return the full native SDK/drain environment for the rollout."""
    return {
        "PYTHONPATH": "/etc/otel-source:/app/backend",
        "PYTHONDONTWRITEBYTECODE": "1",
        "ENABLE_OTEL": "true",
        "ENABLE_OTEL_TRACES": "true",
        "ENABLE_OTEL_METRICS": "false",
        "ENABLE_OTEL_LOGS": "false",
        "OTEL_OTLP_SPAN_EXPORTER": "http",
        "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
        "OTEL_EXPORTER_OTLP_TRACES_PROTOCOL": "http/protobuf",
        "OTEL_EXPORTER_OTLP_ENDPOINT": ENDPOINT,
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": ENDPOINT,
        "OTEL_EXPORTER_OTLP_INSECURE": "false",
        "OTEL_EXPORTER_OTLP_CERTIFICATE": "/etc/otel-client/ca.crt",
        "OTEL_EXPORTER_OTLP_CLIENT_CERTIFICATE": "/etc/otel-client/tls.crt",
        "OTEL_EXPORTER_OTLP_CLIENT_KEY": "/etc/otel-client/tls.key",
        "OTEL_EXPORTER_OTLP_HEADERS": "Connection=close",
        "OTEL_BASIC_AUTH_USERNAME": "",
        "OTEL_BASIC_AUTH_PASSWORD": "",
        "OTEL_SERVICE_NAME": "open-webui",
        "OTEL_TRACES_SAMPLER": "always_on",
        "OTEL_METRICS_EXPORTER": "none",
        "OTEL_LOGS_EXPORTER": "none",
        "OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_SERVER_REQUEST": "",
        "OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_SERVER_RESPONSE": "",
        "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT": "NO_CONTENT",
        "UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN": "7200",
    }


def environment_matches(entry: object, name: str, value: str) -> bool:
    """Check one live EnvVar against the canonical default representation.

    Kubernetes omits an explicit empty EnvVar.value in its API
    representation; only that exact canonical default is accepted,
    never valueFrom or other fields.
    """
    return entry == {"name": name, "value": value} or (value == "" and entry == {"name": name})


def require(expected: object, message: str) -> None:
    """Enforce an invariant, failing with the given message."""
    if not expected:
        raise ValueError(message)


def run(output: Path, *, apply: bool) -> None:
    """Verify every gate, then optionally roll the fenced SDK deployment out."""
    os.umask(0o077)
    controller = Path.home() / "Library/Application Support/homelab/otel-controller"
    require(
        output.resolve().is_relative_to(controller.resolve()),
        "Private preimages must remain in durable controller root",
    )
    evidence = ROOT / "deploy/monitoring/migration-evidence"
    bootstrap = _g(
        json.loads((evidence / "open-webui-sdk-early-bootstrap-20261101.json").read_text())
    )
    renewal = _g(json.loads((evidence / "open-webui-sdk-leaf-renewal-20261101.json").read_text()))
    bootstrap_source = _g(bootstrap["source"])
    renewal_source = _g(renewal["source"])
    renewal_backends = _l(renewal["backend"])
    require(
        bootstrap["sourceConfigMapData"] == source_data()
        and bootstrap_source["success"]
        and bootstrap_source["earlyBootstrapRequiredWithoutManualFallback"]
        and _g(bootstrap["backend"])["success"]
        and renewal_source["success"]
        and renewal_source["sameNativeProviderAndExporterInstance"]
        and renewal_source["sdkLeafReloadVerified"]
        and _g(renewal["rotation"])["clientKeypairRotationVerified"]
        and len(renewal_backends) == RENEWAL_BACKEND_GATES
        and all(_g(x)["success"] for x in renewal_backends)
        and all(_g(bootstrap_source["unsafeAndDuplicateInstrumentorsDisabled"]).values()),
        "Exact source/profile/bootstrap/renewal/backend gates must pass before enablement",
    )
    kube = BOOTSTRAP.kube
    deployment = kube("-n", "llm", "get", "deployment", "open-webui", "-o", "json")
    spec = _g(deployment["spec"])
    template = _g(spec["template"])
    pod = _g(template["spec"])
    containers = _l(pod["containers"])
    container = _g(next(c for c in containers if _g(c)["name"] == "open-webui"))
    require(
        cast("str", container["image"]).split("@")[-1]
        == cast("str", bootstrap["testedImage"]).split("@")[-1],
        "Production image differs from tested pinned runtime",
    )
    require(
        deployment["spec"].get("replicas", 1) == 1
        and deployment["spec"].get("strategy", {}).get("type") == "Recreate"
        and deployment.get("status", {}).get("availableReplicas") == 1,
        "Require healthy single SQLite-safe Recreate deployment",
    )
    current = {_g(e)["name"]: e for e in _l(container.get("env", []))}

    for name, value in sdk_environment().items():
        require(
            name not in current or environment_matches(current[name], name, value),
            "Unreviewed conflicting SDK/drain environment",
        )
    cm_name = source_configmap_name()
    volumes: list[dict[str, object]] = [
        {"name": "otel-source", "configMap": {"name": cm_name, "defaultMode": 420}},
        {
            "name": "otel-client",
            "secret": {"secretName": "otel-app-tls-open-webui", "defaultMode": 256},
        },
    ]
    mounts: list[dict[str, object]] = [
        {"name": "otel-source", "mountPath": "/etc/otel-source", "readOnly": True},
        {"name": "otel-client", "mountPath": "/etc/otel-client", "readOnly": True},
    ]
    for desired, existing in [
        (volumes, _l(pod.get("volumes", []))),
        (mounts, _l(container.get("volumeMounts", []))),
    ]:
        require(
            not any(
                any(_g(old)["name"] == item["name"] and old != item for old in existing)
                for item in desired
            ),
            "Conflicting credential/bootstrap volume or mount",
        )
    fingerprint = hashlib.sha256(
        json.dumps({"env": sdk_environment(), "source": source_data()}, sort_keys=True).encode()
    ).hexdigest()
    output.mkdir(mode=0o700)
    (output / "deployment-before-private.json").write_text(json.dumps(deployment, indent=2))
    receipt = {
        "applied": False,
        "configurationSHA256": fingerprint,
        "sourceConfigMap": cm_name,
        "modelDatabaseImageAuthAndMetricsOwnershipChanged": False,
        "oldPodsForceKilled": False,
        "concurrentSqliteReplicasCreated": False,
        "productionSdkCoverageVerified": False,
    }

    def record() -> None:
        (output / "result.json").write_text(json.dumps(receipt, indent=2) + "\n")

    record()
    if not apply:
        print(json.dumps(receipt))
        return
    cm = kube("-n", "llm", "get", "configmap", cm_name, "--ignore-not-found", "-o", "json")
    if cm:
        require(
            cm.get("data") == source_data() and cm.get("immutable"),
            "Immutable source bootstrap mismatch",
        )
    else:
        kube(
            "create",
            "-f",
            "-",
            "-o",
            "json",
            document={
                "apiVersion": "v1",
                "kind": "ConfigMap",
                "immutable": True,
                "metadata": {"namespace": "llm", "name": cm_name},
                "data": source_data(),
            },
        )
    template_annotations = _g(template.get("metadata", {})).get("annotations", {})
    if (
        _g(template_annotations).get("homelab.alchemmist.xyz/sdk-configuration-sha256")
        == fingerprint
        and all(
            environment_matches(current.get(name), name, value)
            for name, value in sdk_environment().items()
        )
        and all(entry in _l(pod.get("volumes", [])) for entry in volumes)
        and all(entry in _l(container.get("volumeMounts", [])) for entry in mounts)
        and cast("int", pod.get("terminationGracePeriodSeconds", 0)) >= DRAIN_GRACE_SECONDS
    ):
        receipt.update(alreadyReconciled=True, newSdkPodReady=True)
        record()
        print(json.dumps(receipt))
        return
    patch = {
        "metadata": {"resourceVersion": deployment["metadata"]["resourceVersion"]},
        "spec": {
            "template": {
                "metadata": {
                    "annotations": {"homelab.alchemmist.xyz/sdk-configuration-sha256": fingerprint}
                },
                "spec": {
                    "terminationGracePeriodSeconds": max(
                        DRAIN_GRACE_SECONDS,
                        cast("int", pod.get("terminationGracePeriodSeconds", 30)),
                    ),
                    "volumes": volumes,
                    "containers": [
                        {
                            "name": "open-webui",
                            "env": [{"name": k, "value": v} for k, v in sdk_environment().items()],
                            "volumeMounts": mounts,
                        }
                    ],
                },
            }
        },
    }
    kube(
        "-n",
        "llm",
        "patch",
        "deployment",
        "open-webui",
        "--type=strategic",
        "-p",
        json.dumps(patch),
        "--dry-run=server",
        "-o",
        "json",
    )
    kube(
        "-n",
        "llm",
        "patch",
        "deployment",
        "open-webui",
        "--type=strategic",
        "-p",
        json.dumps(patch),
        "-o",
        "json",
    )
    receipt["applied"] = True
    record()
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        live = kube("-n", "llm", "get", "deployment", "open-webui", "-o", "json")
        pods = kube("-n", "llm", "get", "pods", "-l", "app=open-webui", "-o", "json")["items"]
        matching = [
            p
            for p in pods
            if p["metadata"]
            .get("annotations", {})
            .get("homelab.alchemmist.xyz/sdk-configuration-sha256")
            == fingerprint
            and any(
                c["type"] == "Ready" and c["status"] == "True"
                for c in p.get("status", {}).get("conditions", [])
            )
        ]
        if (
            live.get("status", {}).get("observedGeneration", 0) >= live["metadata"]["generation"]
            and matching
        ):
            receipt.update(newSdkPodReady=True, sdkPods=[p["metadata"]["name"] for p in matching])
            record()
            print(json.dumps(receipt))
            return
        time.sleep(5)
    msg = (
        "Readiness or natural request drain pending; preserve preimages, "
        "never force kill or automatically delete/restore DB"
    )
    raise ValueError(msg)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    run(args.output, apply=args.apply)
