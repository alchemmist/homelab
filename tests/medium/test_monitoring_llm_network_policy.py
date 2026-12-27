"""Offline composed-render contract for LLM monitoring policy targets."""

import pathlib
import shutil
import unittest
from typing import cast

import yaml

from ci.quality.common import command

ROOT = pathlib.Path(__file__).resolve().parents[2]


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


def selector_matches(selector: dict[str, object], labels: dict[str, str]) -> bool:
    """Apply Kubernetes label-selector semantics; unsupported operators fail closed."""
    match_labels = cast("dict[str, str]", selector.get("matchLabels", {}))
    if not all(labels.get(key) == value for key, value in match_labels.items()):
        return False
    expressions = cast("list[dict[str, object]]", selector.get("matchExpressions", []))
    return all(_expression_matches(expression, labels) for expression in expressions)


def _expression_matches(expression: dict[str, object], labels: dict[str, str]) -> bool:
    """Evaluate one matchExpression; unknown operators fail closed."""
    key = cast("str", expression["key"])
    operator = cast("str", expression["operator"])
    values = cast("list[str]", expression.get("values", []))
    present = key in labels
    if operator == "In":
        return present and labels[key] in values
    if operator == "NotIn":
        return not present or labels[key] not in values
    if operator == "Exists":
        return present
    return operator == "DoesNotExist" and not present


@unittest.skipUnless(shutil.which("helm"), "helm unavailable")
class MonitoringLlmNetworkPolicyTests(unittest.TestCase):
    """Verify monitoring policies against separately rendered workload owners."""

    def render(
        self, release: str, chart: str, namespace: str, *values: str
    ) -> list[dict[str, object]]:
        """Render one Git-owned chart without contacting a cluster."""
        helm = shutil.which("helm")
        assert helm is not None
        args = [helm, "template", release, chart, "--namespace", namespace]
        for value in values:
            args += ["--values", value]
        result = command(args)
        return [doc for doc in yaml.safe_load_all(result.stdout) if isinstance(doc, dict)]

    def test_muse_authenticated_queue_gauges(self) -> None:
        """Only the two pinned llama.cpp gauges receive the LMS model label."""
        docs = self.render("monitoring-llm", "charts/monitoring-llm", "llm")
        monitor = next(d for d in docs if _mapping(d, "metadata")["name"] == "monitoring-muse")
        (endpoint,) = _sequence(_mapping(monitor, "spec"), "podMetricsEndpoints")
        assert endpoint["authorization"] == {
            "type": "Bearer",
            "credentials": {"name": "muse-api", "key": "api-key"},
        }
        processing, deferred, label = _sequence(endpoint, "metricRelabelings")
        for rule, source, target in (
            (processing, "requests_processing", "running"),
            (deferred, "requests_deferred", "waiting"),
        ):
            assert rule == {
                "sourceLabels": ["__name__"],
                "regex": f"llamacpp:{source}",
                "targetLabel": "__name__",
                "replacement": f"vllm:num_requests_{target}",
            }
        assert label == {
            "sourceLabels": ["__name__"],
            "regex": "vllm:num_requests_(running|waiting)",
            "targetLabel": "model_name",
            "replacement": "muse-glimmer-1.5-30b",
        }

    def test_vllm_policy_selects_only_the_separately_owned_vllm_pod(self) -> None:
        """The ingress policy matches the actual vLLM release label, not a guess.

        The real Argo-owned prometheus release is rendered: its
        Service selector is the operator-backed Pod label
        contract, and no synthetic workload is used.
        """
        policy_docs = self.render("monitoring-llm", "charts/monitoring-llm", "llm")
        vllm_docs = self.render("vllm", "charts/vllm", "llm")
        policy = next(
            doc
            for doc in policy_docs
            if doc.get("kind") == "NetworkPolicy"
            and _mapping(doc, "metadata")["name"] == "vllm-monitoring"
        )
        workload = next(doc for doc in vllm_docs if doc.get("kind") == "Deployment")
        selector = _mapping(_mapping(policy, "spec"), "podSelector")
        workload_labels = cast(
            "dict[str, str]",
            _mapping(
                _mapping(_mapping(_mapping(workload, "spec"), "template"), "metadata"), "labels"
            ),
        )
        assert selector == {"matchLabels": {"app": "vllm"}}
        assert selector_matches(selector, workload_labels)
        assert _mapping(workload, "metadata").get("namespace", "llm") == _mapping(
            policy, "metadata"
        ).get("namespace", "llm")
        spec = _mapping(policy, "spec")
        assert spec["policyTypes"] == ["Ingress"]
        assert _sequence(_sequence(spec, "ingress")[0], "ports") == [
            {"protocol": "TCP", "port": 8000}
        ]
        peers = _sequence(_sequence(spec, "ingress")[0], "from")
        assert peers == [
            {
                "namespaceSelector": {
                    "matchLabels": {"kubernetes.io/metadata.name": "cattle-monitoring-system"}
                },
                "podSelector": {
                    "matchLabels": {
                        "app.kubernetes.io/name": "prometheus",
                        "operator.prometheus.io/name": "kube-prometheus-stack-prometheus",
                    }
                },
            }
        ]
        prometheus_docs = self.render(
            "kube-prometheus-stack",
            "charts/prometheus",
            "cattle-monitoring-system",
            "charts/prometheus/alert-graphs.values.yaml",
        )
        prometheus_service = next(
            obj
            for obj in prometheus_docs
            if obj.get("kind") == "Service"
            and _mapping(obj, "metadata")["name"] == "kube-prometheus-stack-prometheus"
        )
        assert _mapping(prometheus_service, "spec")["selector"] == _mapping(
            _mapping(peers[0], "podSelector"), "matchLabels"
        )

    def test_target_selector_fails_closed_without_the_separately_rendered_owner(self) -> None:
        """Removing or changing the real owner must not manufacture a selector match."""
        policies = self.render("monitoring-llm", "charts/monitoring-llm", "llm")
        owners = self.render("vllm", "charts/vllm", "llm")
        policy = next(
            doc
            for doc in policies
            if doc.get("kind") == "NetworkPolicy"
            and _mapping(doc, "metadata")["name"] == "vllm-monitoring"
        )
        workload = next(doc for doc in owners if doc.get("kind") == "Deployment")
        selector = _mapping(_mapping(policy, "spec"), "podSelector")
        labels = cast(
            "dict[str, str]",
            _mapping(
                _mapping(_mapping(_mapping(workload, "spec"), "template"), "metadata"), "labels"
            ),
        )
        assert selector_matches(selector, labels)
        assert not selector_matches(selector, {**labels, "app": "not-vllm"})
        assert not any(
            selector_matches(
                selector,
                cast(
                    "dict[str, str]",
                    _mapping(
                        _mapping(_mapping(_mapping(doc, "spec"), "template"), "metadata"),
                        "labels",
                    ),
                ),
            )
            for doc in policies
            if doc.get("kind") in {"Deployment", "DaemonSet", "StatefulSet", "Job"}
        )

    def test_status_policy_remains_narrow_pending_its_external_owner(self) -> None:
        """Do not broaden an unverified status selector to mask its dangling target."""
        docs = self.render("monitoring-llm", "charts/monitoring-llm", "llm")
        policy = next(
            doc
            for doc in docs
            if doc.get("kind") == "NetworkPolicy"
            and _mapping(doc, "metadata")["name"] == "monitoring-llm-status"
        )
        spec = _mapping(policy, "spec")
        assert _mapping(spec, "podSelector")["matchLabels"] == {"app": "monitoring-llm-status"}
        assert spec["policyTypes"] == ["Ingress"]
        assert _sequence(_sequence(spec, "ingress")[0], "ports") == [
            {"protocol": "TCP", "port": 9108}
        ]
        peers = _mapping(_sequence(_sequence(spec, "ingress")[0], "from")[0], "podSelector")
        assert _mapping(peers, "matchLabels") == {
            "app.kubernetes.io/name": "prometheus",
            "operator.prometheus.io/name": "kube-prometheus-stack-prometheus",
        }
