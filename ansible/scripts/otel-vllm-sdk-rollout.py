"""Proof-gated minimal native vLLM SDK rollout; model/DB/GPU settings untouched.

Requires early-bootstrap, privacy, same-instance renewal and backend receipts.
Preserves long-request drain, requires observed idle running/waiting gauges,
never kills draining pods, never reduces retention or edits application keys.
"""

import argparse
import hashlib
import importlib.util
import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Protocol, cast

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "bootstrap", ROOT / "scripts/otel-production-bootstrap.py"
)
if SPEC is None or SPEC.loader is None:
    msg = "otel-production-bootstrap module spec is unavailable"
    raise RuntimeError(msg)
BOOTSTRAP = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BOOTSTRAP)
ENDPOINT = "https://10.250.0.3:44318/v1/traces"

# A decoded Kubernetes/JSON document node.
type _JSON = dict[str, object]


class _Kube(Protocol):
    """The kube transport injected at call sites: takes argv, returns parsed JSON."""

    def __call__(self, *args: str, document: object | None = None) -> object: ...


def source_data() -> dict[str, str]:
    """Return the pinned privacy-guard and sitecustomize source texts keyed by filename."""
    return {
        "source_privacy.py": (ROOT / "scripts/otel-sdk-source-privacy.py").read_text(),
        "sitecustomize.py": (
            ROOT / "deploy/monitoring/otel/vllm-sitecustomize.py"
        ).read_text(),
    }


def source_configmap_name() -> str:
    """Return the content-addressed ConfigMap name for the pinned SDK sources."""
    return (
        "vllm-otel-source-"
        + hashlib.sha256(
            json.dumps(source_data(), sort_keys=True).encode()
        ).hexdigest()[:16]
    )


def sdk_environment() -> dict[str, str]:
    """Return the exact OTel SDK environment for the vLLM container."""
    return {
        "PYTHONPATH": "/etc/otel-source",
        "PYTHONDONTWRITEBYTECODE": "1",
        "HOMELAB_VLLM_TRACE_ENDPOINT": ENDPOINT,
        "OTEL_EXPORTER_OTLP_TRACES_PROTOCOL": "http/protobuf",
        "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
        "OTEL_EXPORTER_OTLP_ENDPOINT": "https://10.250.0.3:44318",
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": ENDPOINT,
        "OTEL_EXPORTER_OTLP_CERTIFICATE": "/etc/otel-client/ca.crt",
        "OTEL_EXPORTER_OTLP_CLIENT_CERTIFICATE": "/etc/otel-client/tls.crt",
        "OTEL_EXPORTER_OTLP_CLIENT_KEY": "/etc/otel-client/tls.key",
        "OTEL_EXPORTER_OTLP_INSECURE": "false",
        "OTEL_EXPORTER_OTLP_HEADERS": "Connection=close",
        "OTEL_SERVICE_NAME": "vllm",
        "OTEL_TRACES_SAMPLER": "always_on",
        "OTEL_METRICS_EXPORTER": "none",
        "OTEL_LOGS_EXPORTER": "none",
        "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT": "NO_CONTENT",
    }


def trace_arguments(original: list[str]) -> list[str]:
    """Return deployment args with exactly the pinned native traces endpoint appended."""
    flags = [
        i for i, arg in enumerate(original) if arg.startswith("--otlp-traces-endpoint")
    ]
    if flags:
        if len(flags) != 1 or original[flags[0] : flags[0] + 2] != [
            "--otlp-traces-endpoint",
            ENDPOINT,
        ]:
            msg = "Unexpected existing tracing arguments; refuse overwrite"
            raise ValueError(msg)
        return list(original)
    return [*list(original), "--otlp-traces-endpoint", ENDPOINT]


def renewal_gate_passed(renewal: _JSON) -> bool:
    """Return True only when the pinned same-instance leaf renewal receipts passed."""
    return bool(
        renewal["sameInstanceSameExporterNativeLeafRenewalVerified"]
        and len(cast("list[object]", renewal["backend"])) == 2
        and all(
            cast("bool", x["success"]) for x in cast("list[_JSON]", renewal["backend"])
        )
    )


def source_gate_passed(security: _JSON, bootstrap: _JSON) -> bool:
    """Return True only when the pinned privacy-guard and early-bootstrap gates passed."""
    return bool(
        security["guardSourceSHA256"]
        == hashlib.sha256(source_data()["source_privacy.py"].encode()).hexdigest()
        and cast("bool", cast("_JSON", bootstrap["source"])["success"])
        and cast("bool", cast("_JSON", bootstrap["source"])["sourceGuardFactoryActive"])
        and cast("bool", cast("_JSON", bootstrap["backend"])["success"])
        and bootstrap["sourceConfigMapData"] == source_data()
    )


def require_healthy_baseline(
    deployment: _JSON, container: _JSON, security: _JSON
) -> None:
    """Fail unless the live vLLM runtime is the pinned single healthy replica."""
    if (
        cast("str", container["image"]).split("@")[-1]
        != cast("str", cast("_JSON", security["installedRuntime"])["image"]).split("@")[
            -1
        ]
    ):
        msg = "Pinned runtime image differs from tested SDK image"
        raise ValueError(msg)
    if (
        cast("int", cast("_JSON", deployment["spec"]).get("replicas", 1)) != 1
        or cast("_JSON", cast("_JSON", deployment["spec"]).get("status", {})).get(
            "availableReplicas"
        )
        != 1
    ):
        msg = "Expected one healthy original GPU replica"
        raise ValueError(msg)


def require_no_env_conflicts(container: _JSON, environment: dict[str, str]) -> None:
    """Fail if an existing env entry would conflict with the SDK settings."""
    entries = cast("list[_JSON]", container.get("env", []))
    current_env = {cast("str", e["name"]): e for e in entries}
    for name, value in environment.items():
        if name in current_env and current_env[name] != {"name": name, "value": value}:
            msg = "Conflicting SDK environment; never overwrite unreviewed settings"
            raise ValueError(msg)


def require_no_volume_conflicts(
    deployment: _JSON, container: _JSON, desired: tuple[list[_JSON], list[_JSON]]
) -> None:
    """Fail if an existing volume or mount would conflict with the SDK additions."""
    spec = cast(
        "_JSON", cast("_JSON", cast("_JSON", deployment["spec"])["template"])["spec"]
    )
    pairs: list[tuple[list[_JSON], list[object]]] = [
        (desired[0], cast("list[object]", spec.get("volumes", []))),
        (desired[1], cast("list[object]", container.get("volumeMounts", []))),
    ]
    for desired_entries, current in pairs:
        for entry in desired_entries:
            name = entry["name"]
            if any(cast("_JSON", v)["name"] == name and v != entry for v in current):
                msg = "Conflicting existing SDK volume or mount"
                raise ValueError(msg)


def reconciled_state(
    template: _JSON,
    container: _JSON,
    args: list[str],
    volumes: list[_JSON],
    mounts: list[_JSON],
    environment: dict[str, str],
    fingerprint: str,
) -> bool:
    """Return True if the live deployment already matches this SDK configuration."""
    entries = cast("list[_JSON]", container.get("env", []))
    current_env = {cast("str", e["name"]): e for e in entries}
    spec = cast("_JSON", template["spec"])
    return bool(
        cast(
            "_JSON", cast("_JSON", template.get("metadata", {})).get("annotations", {})
        ).get("homelab.alchemmist.xyz/sdk-configuration-sha256")
        == fingerprint
        and container["args"] == args
        and all(
            current_env.get(name) == {"name": name, "value": value}
            for name, value in environment.items()
        )
        and all(
            entry in cast("list[object]", spec.get("volumes", [])) for entry in volumes
        )
        and all(
            entry in cast("list[object]", container.get("volumeMounts", []))
            for entry in mounts
        )
        and cast("int", spec.get("terminationGracePeriodSeconds", 0)) >= 7200
    )


def observe_idle(kube: _Kube, receipt: _JSON, record: Callable[[], None]) -> None:
    """Sample native running/waiting gauges three times, refusing active traffic."""
    # Read only numeric native running/waiting gauges, never prompts or keys.
    code = """import urllib.request,re,json
text=urllib.request.urlopen('http://127.0.0.1:8000/metrics',timeout=4).read(8388609)
if len(text)>8388608:raise ValueError('Metric budget exceeded')
result={}
for kind in ['running','waiting']:
 values=re.findall(r'^vllm:num_requests_'+kind+r'(?:\\{[^\\n]*\\})?\\s+([0-9.eE+-]+)\\s*$',text.decode(),re.M)
 if not values:raise ValueError('Required idle gauge absent')
 result[kind]=sum(float(value)for value in values)
print(json.dumps(result))"""
    observations: list[object] = []
    receipt["idleObservations"] = observations
    for _ in range(3):
        observed = kube("-n", "llm", "exec", "deploy/vllm", "--", "python3", "-c", code)
        observations.append(observed)
        record()
        if observed != {"running": 0.0, "waiting": 0.0}:
            msg = "Active or queued inference; do not restart or force drain"
            raise ValueError(msg)
        time.sleep(5)


def ready_sdk_pods(pods: list[_JSON], fingerprint: str) -> list[_JSON]:
    """Return the running pods already carrying this SDK configuration fingerprint."""
    return [
        p
        for p in pods
        if cast("_JSON", cast("_JSON", p["metadata"]).get("annotations", {})).get(
            "homelab.alchemmist.xyz/sdk-configuration-sha256"
        )
        == fingerprint
        and any(
            cast("str", c["type"]) == "Ready" and c["status"] == "True"
            for c in cast(
                "list[_JSON]", cast("_JSON", p.get("status", {})).get("conditions", [])
            )
        )
    ]


def rollout_settled(live: _JSON, matching: list[_JSON]) -> bool:
    """Return True once the rollout generation is observed with a ready SDK pod."""
    return bool(
        cast("int", cast("_JSON", live.get("status", {})).get("observedGeneration", 0))
        >= cast("int", cast("_JSON", live["metadata"])["generation"])
        and matching
    )


def wait_sdk_rollout(kube: _Kube, receipt: _JSON, fingerprint: str) -> bool:
    """Poll until the new SDK pod is ready; return True on success, False on timeout."""
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        live = cast(
            "_JSON", kube("-n", "llm", "get", "deployment", "vllm", "-o", "json")
        )
        pods = cast(
            "list[_JSON]",
            cast(
                "_JSON",
                kube("-n", "llm", "get", "pods", "-l", "app=vllm", "-o", "json"),
            )["items"],
        )
        matching = ready_sdk_pods(pods, fingerprint)
        if rollout_settled(live, matching):
            receipt.update(
                {
                    "newSdkPodReady": True,
                    "sdkPods": [
                        cast("str", cast("_JSON", p["metadata"])["name"])
                        for p in matching
                    ],
                }
            )
            return True
        time.sleep(5)
    return False


def run(output: Path, *, apply: bool, switcher_receipt: Path | None = None) -> None:
    """Verify pinned gates, then patch (or dry-run) the vLLM deployment for the OTel SDK."""
    os.umask(0o077)
    controller = Path.home() / "Library/Application Support/homelab/otel-controller"
    if not output.resolve().is_relative_to(controller.resolve()):
        msg = "Private preimages must remain in durable controller root"
        raise ValueError(msg)
    evidence = ROOT / "deploy/monitoring/migration-evidence"
    security = json.loads(
        (evidence / "vllm-native-sdk-security-canaries-20261101.json").read_text()
    )
    renewal = json.loads((evidence / "vllm-sdk-leaf-renewal-20261101.json").read_text())
    bootstrap = json.loads(
        (evidence / "vllm-sdk-early-bootstrap-20261101.json").read_text()
    )
    if not (renewal_gate_passed(renewal) and source_gate_passed(security, bootstrap)):
        msg = "Pinned source privacy/bootstrap/renewal/backend gates have not passed"
        raise ValueError(msg)
    kube = BOOTSTRAP.kube
    deployment = kube("-n", "llm", "get", "deployment", "vllm", "-o", "json")
    container = next(
        c
        for c in deployment["spec"]["template"]["spec"]["containers"]
        if c["name"] == "vllm"
    )
    require_healthy_baseline(deployment, container, security)
    environment = sdk_environment()
    args = trace_arguments(container["args"])
    require_no_env_conflicts(container, environment)
    cm_name = source_configmap_name()
    volumes: list[_JSON] = [
        {"name": "otel-source", "configMap": {"name": cm_name, "defaultMode": 420}},
        {
            "name": "otel-client",
            "secret": {"secretName": "otel-app-tls-vllm", "defaultMode": 256},
        },
    ]
    mounts: list[_JSON] = [
        {"name": "otel-source", "mountPath": "/etc/otel-source", "readOnly": True},
        {"name": "otel-client", "mountPath": "/etc/otel-client", "readOnly": True},
    ]
    require_no_volume_conflicts(deployment, container, (volumes, mounts))
    fingerprint = hashlib.sha256(
        json.dumps(
            {"env": environment, "source": source_data(), "endpoint": ENDPOINT},
            sort_keys=True,
        ).encode()
    ).hexdigest()
    patch = {
        "metadata": {"resourceVersion": deployment["metadata"]["resourceVersion"]},
        "spec": {
            "template": {
                "metadata": {
                    "annotations": {
                        "homelab.alchemmist.xyz/sdk-configuration-sha256": fingerprint
                    }
                },
                "spec": {
                    "terminationGracePeriodSeconds": max(
                        7200,
                        deployment["spec"]["template"]["spec"].get(
                            "terminationGracePeriodSeconds", 30
                        ),
                    ),
                    "volumes": volumes,
                    "containers": [
                        {
                            "name": "vllm",
                            "args": args,
                            "env": [
                                {"name": name, "value": value}
                                for name, value in environment.items()
                            ],
                            "volumeMounts": mounts,
                        }
                    ],
                },
            }
        },
    }
    output.mkdir(mode=0o700)
    (output / "deployment-before-private.json").write_text(
        json.dumps(deployment, indent=2)
    )
    receipt = {
        "applied": False,
        "configurationSHA256": fingerprint,
        "sourceConfigMap": cm_name,
        "modelDatabaseCacheGpuAndMetricsOwnershipChanged": False,
        "oldPodsForceKilled": False,
        "productionSdkCoverageVerified": False,
    }

    def record() -> None:
        (output / "result.json").write_text(json.dumps(receipt, indent=2) + "\n")

    record()
    if not apply:
        print(json.dumps(receipt))
        return
    current_cm = kube(
        "-n", "llm", "get", "configmap", cm_name, "--ignore-not-found", "-o", "json"
    )
    if current_cm:
        if current_cm.get("data") != source_data() or not current_cm.get("immutable"):
            msg = "Immutable privacy bootstrap ConfigMap mismatch"
            raise ValueError(msg)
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
                "metadata": {"name": cm_name, "namespace": "llm"},
                "data": source_data(),
            },
        )
    template = deployment["spec"]["template"]
    if reconciled_state(
        template, container, args, volumes, mounts, environment, fingerprint
    ):
        receipt.update(alreadyReconciled=True, newSdkPodReady=True)
        record()
        print(json.dumps(receipt))
        return
    observe_idle(kube, receipt, record)
    kube(
        "-n",
        "llm",
        "patch",
        "deployment",
        "vllm",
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
        "vllm",
        "--type=strategic",
        "-p",
        json.dumps(patch),
        "-o",
        "json",
    )
    receipt["applied"] = True
    record()
    if wait_sdk_rollout(kube, receipt, fingerprint):
        record()
        print(json.dumps(receipt))
        return
    msg_0 = (
        "Candidate readiness/drain pending; preimages retained, "
        "no force kill or destructive automatic rollback"
    )
    raise ValueError(msg_0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--switcher-receipt", type=Path)
    args = parser.parse_args()
    run(args.output, apply=args.apply, switcher_receipt=args.switcher_receipt)
