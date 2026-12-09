#!/usr/bin/env python3
"""Fresh, secret-free, network-denied validation of the OpenHands demo snapshot.

Operator-only; never run candidate code on the operator laptop. Original tests are
from Git, not the agent workspace. Creates only uniquely named temporary resources
in identity and cleans up those exact resources. No PVC/production writes.
"""

import hashlib
import json
import secrets
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parents[1]
IMAGE = (
    "ghcr.io/openhands/agent-canvas:1.43.0"
    "@sha256:bcdbb3fb9610f14eda67f39fc609f162ad8c3c28697d6ff3f4adae55c15c3f1d"
)


def kubectl(*args: str, data: bytes | None = None) -> bytes:
    """Run one reviewed kubectl read and return its raw output."""
    return subprocess.check_output(["kubectl", *args], input=data)


def selector_matches(selector: Mapping[str, object], labels: Mapping[str, str]) -> bool:
    """Report whether one pod selector rule set matches the given label mapping."""
    match_labels = cast("Mapping[str, str]", selector.get("matchLabels", {}))
    if any(labels.get(k) != v for k, v in match_labels.items()):
        return False
    for rule in cast("list[Mapping[str, object]]", selector.get("matchExpressions", [])):
        key, op = cast("str", rule["key"]), cast("str", rule["operator"])
        values = cast("list[str]", rule.get("values", []))
        if op == "In":
            matches = key in labels and labels[key] in values
        elif op == "NotIn":
            matches = key not in labels or labels[key] not in values
        elif op == "Exists":
            matches = key in labels
        elif op == "DoesNotExist":
            matches = key not in labels
        else:
            msg = "Unknown label selector operator"
            raise ValueError(msg)
        if not matches:
            return False
    return True


def resources(
    name: str, candidate: str, original: str
) -> "tuple[dict[str, object], dict[str, object], dict[str, object]]":
    """Build the uniquely named validation snapshot, isolation policy and job."""
    labels = {"app": name, "homelab-app": "openhands-demo-validation"}
    cm: dict[str, object] = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": name, "namespace": "identity", "labels": labels},
        "data": {"intervals.py": candidate, "test_intervals.py": original},
    }
    np: dict[str, object] = {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": name, "namespace": "identity"},
        "spec": {
            "podSelector": {"matchLabels": {"app": name}},
            "policyTypes": ["Ingress", "Egress"],
            "ingress": [],
            "egress": [],
        },
    }
    pod: dict[str, object] = {
        "restartPolicy": "Never",
        "automountServiceAccountToken": False,
        "nodeSelector": {"kubernetes.io/hostname": "socrat-5"},
        "securityContext": {
            "runAsNonRoot": True,
            "runAsUser": 10001,
            "runAsGroup": 10001,
            "seccompProfile": {"type": "RuntimeDefault"},
        },
        "volumes": [{"name": "snapshot", "configMap": {"name": name}}],
        "containers": [
            {
                "name": "validate",
                "image": IMAGE,
                "imagePullPolicy": "IfNotPresent",
                "command": [
                    "python",
                    "-B",
                    "-m",
                    "unittest",
                    "-v",
                    "test_intervals.py",
                ],
                "workingDir": "/snapshot",
                "env": [{"name": "PYTHONDONTWRITEBYTECODE", "value": "1"}],
                "volumeMounts": [{"name": "snapshot", "mountPath": "/snapshot", "readOnly": True}],
                "securityContext": {
                    "allowPrivilegeEscalation": False,
                    "readOnlyRootFilesystem": True,
                    "capabilities": {"drop": ["ALL"]},
                },
                "resources": {
                    "requests": {"cpu": "25m", "memory": "32Mi"},
                    "limits": {"cpu": "200m", "memory": "128Mi"},
                },
            }
        ],
    }
    job: dict[str, object] = {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": name, "namespace": "identity", "labels": labels},
        "spec": {
            "activeDeadlineSeconds": 45,
            "backoffLimit": 0,
            "ttlSecondsAfterFinished": 300,
            "template": {"metadata": {"labels": labels}, "spec": pod},
        },
    }
    return cm, np, job


def main() -> None:
    """Run one fresh network-denied independent validation of the demo snapshot.

    NetworkPolicies are additive, so an overlapping allow
    policy defeats deny-all: inspect the live policy set too.
    On deletion failure, retain the isolation policy and
    snapshot, and fail visibly — never remove the isolation
    policy while any candidate process can run.
    """
    base = "/home/openhands/workspace/the-loop-demo/"
    candidate = kubectl(
        "-n", "openhands", "exec", "openhands-0", "--", "cat", base + "intervals.py"
    ).decode()
    original = (
        ROOT / "deploy/openhands/integration/the-loop-demo/test_intervals.py.fixture"
    ).read_text()
    live_tests = kubectl(
        "-n",
        "openhands",
        "exec",
        "openhands-0",
        "--",
        "cat",
        base + "test_intervals.py",
    ).decode()
    if live_tests != original:
        msg = "STOP: agent modified acceptance tests"
        raise SystemExit(msg)
    name = "openhands-demo-validation-" + secrets.token_hex(4)
    cm, np, job = resources(name, candidate, original)
    policies = json.loads(kubectl("-n", "identity", "get", "networkpolicy", "-o", "json"))
    job_spec = cast("dict[str, object]", job["spec"])
    job_template = cast("dict[str, object]", job_spec["template"])
    template_meta = cast("dict[str, object]", job_template["metadata"])
    labels = cast("dict[str, str]", template_meta["labels"])
    if any(selector_matches(p["spec"]["podSelector"], labels) for p in policies["items"]):
        msg = "STOP: overlapping NetworkPolicy; isolation not established"
        raise SystemExit(msg)
    created = []
    try:
        for kind, obj in [("configmap", cm), ("networkpolicy", np), ("job", job)]:
            kubectl("create", "-f", "-", data=json.dumps(obj).encode())
            created.append(kind)
        wait = subprocess.run(
            [
                "kubectl",
                "-n",
                "identity",
                "wait",
                "--for=condition=complete",
                "job/" + name,
                "--timeout=65s",
            ],
            capture_output=True,
            check=False,
        )
        logs = kubectl("-n", "identity", "logs", "job/" + name).decode()
        print(logs)
        status = json.loads(kubectl("-n", "identity", "get", "job", name, "-o", "json"))["status"]
        ok = wait.returncode == 0 and status.get("succeeded") == 1
        report = {
            "candidate_sha256": hashlib.sha256(candidate.encode()).hexdigest(),
            "tests_sha256": hashlib.sha256(original.encode()).hexdigest(),
            "tests_unchanged": True,
            "fresh_job": name,
            "independent_success": ok,
            "credentials": False,
            "network": "deny-all",
            "readonly_snapshot": True,
        }
        print(json.dumps(report))
        if not ok:
            msg = "Independent validation failed"
            raise SystemExit(msg)
    finally:
        for kind in reversed(created):
            subprocess.run(
                [
                    "kubectl",
                    "-n",
                    "identity",
                    "delete",
                    kind,
                    name,
                    "--cascade=foreground",
                    "--wait=true",
                    "--timeout=35s",
                    "--ignore-not-found",
                ],
                stdout=subprocess.DEVNULL,
                check=True,
            )


if __name__ == "__main__":
    main()
