"""Offline render checks for LiteLLM infrastructure's cross-release contracts."""

from __future__ import annotations

from pathlib import Path

from ci.quality import charts
from ci.quality.charts import RenderTarget

ROOT = Path(__file__).resolve().parents[2]


def render(release: str, chart: str, *values: str) -> list[dict[str, object]]:
    """Render one actual owning chart in its Argo destination namespace."""
    target = RenderTarget(
        id=release,
        source=chart,
        release=release,
        chart=ROOT / chart,
        namespace="llm",
        values=[ROOT / value for value in values],
        parameters=[],
    )
    result = charts.render(target)
    assert result, f"empty or failed Helm render for {chart}"
    return result


def _mapping(doc: dict[str, object], key: str) -> dict[str, object]:
    """Narrow one nested mapping out of the render without loosening types."""
    value = doc[key]
    assert isinstance(value, dict)
    return value


def _sequence(doc: dict[str, object], key: str) -> list[dict[str, object]]:
    """Narrow one nested list of mappings out of the render."""
    value = doc[key]
    assert isinstance(value, list)
    return [item for item in value if isinstance(item, dict)]


def test_gateway_and_monitoring_policies_select_real_cross_release_workloads() -> None:
    """Compose vLLM, LiteLLM and monitoring renders before judging policy selectors."""
    vllm = render("vllm", "charts/vllm", "charts/vllm/values.yaml")
    litellm = render("litellm", "charts/litellm", "deploy/platform/litellm/values.yaml")
    monitoring = render("monitoring-llm", "charts/monitoring-llm")
    infra = render("litellm-infra", "charts/litellm-infra")
    composed = vllm + litellm + monitoring + infra

    workload_labels = [
        _mapping(_mapping(_mapping(_mapping(obj, "spec"), "template"), "metadata"), "labels")
        for obj in composed
        if obj.get("kind") == "Deployment"
    ]
    policies = [obj for obj in composed if obj.get("kind") == "NetworkPolicy"]
    gateway_policy = next(
        obj for obj in policies if _mapping(obj, "metadata")["name"] == "vllm-gateway-only"
    )
    monitor_policy = next(
        obj for obj in policies if _mapping(obj, "metadata")["name"] == "vllm-monitoring"
    )
    gateway_spec = _mapping(gateway_policy, "spec")
    gateway_match = _mapping(_mapping(gateway_spec, "podSelector"), "matchLabels")
    gateway_ingress = _sequence(gateway_spec, "ingress")[0]
    assert any(
        labels.get("app") == "vllm" and gateway_match.items() <= labels.items()
        for labels in workload_labels
    )
    gateway_peer_match = _mapping(
        _mapping(_sequence(gateway_ingress, "from")[0], "podSelector"), "matchLabels"
    )
    assert any(
        labels.get("app.kubernetes.io/name") == "litellm"
        and labels.get("app.kubernetes.io/instance") == "litellm"
        and gateway_peer_match.items() <= labels.items()
        for labels in workload_labels
    )
    assert _sequence(gateway_ingress, "ports") == [{"protocol": "TCP", "port": 8000}]
    monitor_spec = _mapping(monitor_policy, "spec")
    assert any(
        labels.get("app") == "vllm"
        and _mapping(_mapping(monitor_spec, "podSelector"), "matchLabels").items() <= labels.items()
        for labels in workload_labels
    )
    monitor_peer = _sequence(_sequence(monitor_spec, "ingress")[0], "from")[0]
    assert (
        _mapping(_mapping(monitor_peer, "namespaceSelector"), "matchLabels")[
            "kubernetes.io/metadata.name"
        ]
        == "cattle-monitoring-system"
    )
    prometheus = render(
        "kube-prometheus-stack",
        "charts/prometheus",
        "charts/prometheus/alert-graphs.values.yaml",
    )
    prometheus_service = next(
        obj
        for obj in prometheus
        if obj.get("kind") == "Service"
        and _mapping(obj, "metadata")["name"] == "kube-prometheus-stack-prometheus"
    )
    assert _mapping(prometheus_service, "spec")["selector"] == _mapping(
        _mapping(monitor_peer, "podSelector"), "matchLabels"
    )


def test_branding_runtime_probes_and_read_only_contract_render() -> None:
    """Exercise rendered Nginx lifecycle and init-container filesystem policy."""
    objects = render("litellm-infra", "charts/litellm-infra")
    deployment = next(
        obj
        for obj in objects
        if obj.get("kind") == "Deployment"
        and _mapping(obj, "metadata")["name"] == "litellm-branding"
    )
    pod = _mapping(_mapping(_mapping(deployment, "spec"), "template"), "spec")
    init = next(
        container
        for container in _sequence(pod, "initContainers")
        if container["name"] == "require-existing-branding"
    )
    nginx = next(
        container for container in _sequence(pod, "containers") if container["name"] == "nginx"
    )

    assert _mapping(init, "securityContext")["readOnlyRootFilesystem"] is True
    assert _sequence(init, "volumeMounts")[0]["readOnly"] is True
    assert _mapping(nginx, "securityContext")["readOnlyRootFilesystem"] is True
    assert nginx["livenessProbe"] == {
        "httpGet": {"path": "/health", "port": "http"},
        "periodSeconds": 30,
        "timeoutSeconds": 5,
        "failureThreshold": 3,
    }
