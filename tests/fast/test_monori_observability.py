"""Keep the sync dashboard independent of the worker-only trace credential."""

import json

import pytest
import yaml

from ci.quality.common import command


@pytest.mark.parametrize("enabled", [False, True])
def test_monori_trace_scope(*, enabled: bool) -> None:
    """Never project the client leaf into the web, API, schema or cache workloads."""
    args = [
        "helm",
        "template",
        "monori",
        "charts/monori",
        "-n",
        "monori",
        "-f",
        "deploy/monori/values.yaml",
        "--set",
        "observability.apiTraces=false",
    ]
    if enabled:
        args.extend(["--set", "observability.traces=true"])
    rendered = command(args, timeout=60).stdout
    manifests = list(yaml.safe_load_all(rendered))
    dashboard = next(
        item["data"]
        for item in manifests
        if item and item["kind"] == "ConfigMap" and item["metadata"]["name"] == "monori-bank-sync"
    )
    panels = json.loads(dashboard["monori-bank-sync.json"])["panels"]
    assert {panel["datasource"]["uid"] for panel in panels} == {"loki", "tempo"}
    for panel in panels:
        target = panel["targets"][0]
        if panel["datasource"]["uid"] == "loki":
            assert 'k8s_namespace_name="monori"' in target["expr"]
            assert "bank_sync " in target["expr"]
        else:
            assert 'resource.service.name = "monori-sync"' in target["query"]
    assert rendered.count("otel-app-tls-monori") == int(enabled)
    trace_keys = {
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
        "OTEL_EXPORTER_OTLP_TRACES_CERTIFICATE",
        "OTEL_EXPORTER_OTLP_TRACES_CLIENT_CERTIFICATE",
        "OTEL_EXPORTER_OTLP_TRACES_CLIENT_KEY",
    }
    for key in trace_keys:
        assert rendered.count(key) == int(enabled)
    worker = next(
        item
        for item in manifests
        if item and item["kind"] == "Deployment" and item["metadata"]["name"] == "monori-sync"
    )
    pod = worker["spec"]["template"]["spec"]
    assert "otel-client" not in str(pod["initContainers"])
    container = next(item for item in pod["containers"] if item["name"] == "sync")
    for manifest in manifests:
        if not manifest or manifest["kind"] not in {"Deployment", "Job"}:
            continue
        spec = manifest["spec"]["template"]["spec"]
        for other in [*spec.get("initContainers", []), *spec["containers"]]:
            if other is not container:
                assert not trace_keys.intersection(item["name"] for item in other.get("env", []))
                assert "otel-client" not in str(other.get("volumeMounts", []))
    env = {item["name"]: item.get("value") for item in container["env"]}
    assert "MONORI_CONNECTOR_DEBUG" not in env
    assert env["MONORI_TBANK_RANGE_PILOT"] == env["MONORI_YANDEX_HISTORY_PILOT"] == "1"
    if enabled:
        assert {
            "name": "otel-client",
            "mountPath": "/etc/otel-client",
            "readOnly": True,
        } in container["volumeMounts"]
        assert env["OTEL_EXPORTER_OTLP_TRACES_CLIENT_KEY"] == "/etc/otel-client/tls.key"
        assert env["OTEL_EXPORTER_OTLP_TRACES_CLIENT_CERTIFICATE"] == "/etc/otel-client/tls.crt"
        assert env["OTEL_EXPORTER_OTLP_TRACES_CERTIFICATE"] == "/etc/otel-client/ca.crt"
        assert env["OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"] == (
            "https://otel-application-ingress.cattle-monitoring-system.svc.cluster.local:44318/v1/traces"
        )


def test_api_only_leaf() -> None:
    """The API does not borrow the sync identity or expose its leaf to hooks."""
    rendered = command(
        [
            "helm",
            "template",
            "monori",
            "charts/monori",
            "-n",
            "monori",
            "-f",
            "deploy/monori/values.yaml",
            "--set",
            "observability.traces=false",
        ],
        timeout=60,
    ).stdout
    manifests = list(yaml.safe_load_all(rendered))
    leaves = [
        volume["secret"]["secretName"]
        for item in manifests
        if item and item["kind"] in {"Deployment", "Job"}
        for volume in item["spec"]["template"]["spec"].get("volumes", [])
        if "secret" in volume and volume["secret"]["secretName"].startswith("otel-app-tls-")
    ]
    assert leaves == ["otel-app-tls-monori-api"]
    assert rendered.count("OTEL_EXPORTER_OTLP_TRACES_CLIENT_KEY") == 1
    back = next(
        item
        for item in manifests
        if item and item["kind"] == "Deployment" and item["metadata"]["name"] == "monori-back"
    )
    pod = back["spec"]["template"]["spec"]
    assert "otel-api-client" not in str(pod.get("initContainers"))
    api = next(item for item in pod["containers"] if item["name"] == "back")
    assert {
        "name": "otel-api-client",
        "mountPath": "/etc/otel-client",
        "readOnly": True,
    } in api["volumeMounts"]
    assert {item["name"]: item.get("value") for item in api["env"]}[
        "OTEL_EXPORTER_OTLP_TRACES_CLIENT_KEY"
    ] == "/etc/otel-client/tls.key"
