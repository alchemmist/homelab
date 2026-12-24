"""Offline regression checks for Venice chart namespace and service-account boundaries."""

from __future__ import annotations

import pathlib
import re
import shutil
import subprocess

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]


def render(chart: str, release: str, namespace: str, *args: str) -> str:
    """Render the chart to raw YAML text for local document parsing."""
    helm = shutil.which("helm")
    if helm is None:
        msg = "helm is required for Venice chart render tests"
        raise RuntimeError(msg)
    result = subprocess.run(
        [helm, "template", release, str(ROOT / chart), "--namespace", namespace, *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


def test_venice_api_has_dedicated_tokenless_service_account() -> None:
    """Require a dedicated tokenless ServiceAccount for the venice API.

    The application's required key/cookie inputs and readiness
    contract stay intact.
    """
    docs = [
        doc
        for doc in yaml.safe_load_all(render("charts/venice-api", "venice-api", "venice-review"))
        if doc
    ]
    resources = {(doc["kind"], doc["metadata"]["name"]): doc for doc in docs}
    service_account = resources[("ServiceAccount", "venice-api")]
    assert service_account["automountServiceAccountToken"] is False
    deployment = resources[("Deployment", "venice-api")]
    pod = deployment["spec"]["template"]["spec"]
    assert pod["serviceAccountName"] == "venice-api"
    assert pod["automountServiceAccountToken"] is False
    assert all(doc["metadata"].get("namespace") == "venice-review" for doc in docs)
    app = pod["containers"][0]
    api_key = next(env for env in app["env"] if env["name"] == "API_KEY")
    assert api_key["valueFrom"]["secretKeyRef"] == {"name": "venice-api-env", "key": "API_KEY"}
    assert app["readinessProbe"]["httpGet"]["path"] == "/"
    assert {mount["name"] for mount in app["volumeMounts"]} >= {"cookies", "profile", "shm"}


def test_venice_agent_lab_renders_only_in_release_namespace() -> None:
    docs = [
        doc
        for doc in yaml.safe_load_all(
            render("charts/venice-agent-lab", "venice-agent-lab", "venice-review")
        )
        if doc
    ]
    assert {doc["kind"] for doc in docs} == {
        "ServiceAccount",
        "StatefulSet",
        "Role",
        "RoleBinding",
        "NetworkPolicy",
    }
    assert all(doc["metadata"].get("namespace") == "venice-review" for doc in docs)
    resources = {(doc["kind"], doc["metadata"]["name"]): doc for doc in docs}
    worker = resources[("StatefulSet", "venice-agent-worker")]["spec"]["template"]["spec"]
    assert worker["serviceAccountName"] == "venice-agent-worker"
    assert worker["automountServiceAccountToken"] is False
    policy = resources[("NetworkPolicy", "venice-agent-worker-deny-all")]["spec"]
    assert policy["ingress"] == []
    assert policy["egress"] == []
    rules = resources[("Role", "venice-agent-controller")]["rules"]
    assert rules == [
        {
            "apiGroups": [""],
            "resources": ["pods"],
            "resourceNames": ["venice-agent-worker-0"],
            "verbs": ["get", "delete"],
        },
        {
            "apiGroups": [""],
            "resources": ["pods/exec"],
            "resourceNames": ["venice-agent-worker-0"],
            "verbs": ["get", "create"],
        },
    ]


def test_bridge_accepts_only_expected_flash_labels() -> None:
    """Check production selector behavior without submitting a browser prompt."""
    rendered = render(
        "charts/venice-api",
        "venice-api",
        "venice-review",
        "-f",
        str(ROOT / "deploy/venice-api/values.yaml"),
    )
    [selector] = [
        entry["value"]
        for doc in yaml.safe_load_all(rendered)
        if doc and doc["kind"] == "Deployment"
        for container in doc["spec"]["template"]["spec"]["containers"]
        if container["name"] == "bridge"
        for entry in container["env"]
        if entry["name"] == "MODEL_MATCH"
    ]
    pattern = re.compile(selector, re.IGNORECASE)
    assert pattern.search("DeepSeek V4.1 Flash Unrestricted")
    assert pattern.search("DeepSeek V4.1 Flash Uncensored")
    assert not pattern.search("DeepSeek V4.1 Flash")
    assert not pattern.search("DeepSeek V4.1 Flash Unrestricted Preview")
    assert not pattern.search("DeepSeek V4.2 Flash Unrestricted")
