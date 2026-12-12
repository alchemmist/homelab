"""Tests for relocating Prometheus storage and configuration."""

import importlib.util
import unittest
from pathlib import Path
from types import ModuleType
from typing import TypedDict


def load(relative: str) -> ModuleType:
    source = Path(__file__).resolve().parents[3] / relative
    spec = importlib.util.spec_from_file_location(source.stem, source)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


RELOCATE = load("ansible/roles/monitoring_thanos/files/prometheus_relocate.py")
GUARD = load("ansible/roles/monitoring_k3s/files/prometheus_scrape_guard.py")


class PodFixture(TypedDict, total=False):
    """Mutable subset of a consumer pod used by relocation checks."""

    metadata: dict[str, str]
    spec: dict[str, object]
    status: dict[str, object]


class VolumeFixture(TypedDict, total=False):
    """Volume with an independently editable claim reference and affinity."""

    spec: dict[str, dict[str, object]]
    status: dict[str, object]


def pod(node: str) -> PodFixture:
    """Build one nodeName-selected pod fragment."""
    return {
        "metadata": {"name": "prometheus-kube-prometheus-stack-prometheus-0"},
        "spec": {"nodeName": node},
    }


DEFAULT_CLAIM = (
    "prometheus-kube-prometheus-stack-prometheus-db-prometheus-kube-prometheus-stack-prometheus-0"
)


def volume(node: str, claim: str = DEFAULT_CLAIM) -> VolumeFixture:
    """Build one claim-selected volume fragment."""
    return {
        "spec": {
            "claimRef": {"name": claim},
            "nodeAffinity": {
                "required": {
                    "nodeSelectorTerms": [
                        {
                            "matchExpressions": [
                                {
                                    "key": "kubernetes.io/hostname",
                                    "operator": "In",
                                    "values": [node],
                                },
                            ]
                        }
                    ]
                }
            },
        },
    }


class RelocateTests(unittest.TestCase):
    """Check the Prometheus relocate decision logic."""

    def test_same_node_proceeds_without_the_flag(self) -> None:
        """Same node proceeds without the flag."""
        decision = RELOCATE.evaluate(
            {
                "desired": "socrat-0",
                "relocate": False,
                "pods": [pod("socrat-0")],
                "volumes": [],
            }
        )
        assert decision["action"] == "proceed"

    def test_socrat_1_volume_is_refused_even_with_the_legacy_flag(self) -> None:
        """Socrat 1 volume is refused even with the legacy flag."""
        payload = {
            "desired": "socrat-0",
            "relocate": False,
            "pods": [],
            "volumes": [volume("socrat-1")],
        }
        assert RELOCATE.evaluate(payload)["action"] == "refuse"
        payload["relocate"] = True
        decision = RELOCATE.evaluate(payload)
        assert decision["action"] == "refuse"
        assert decision["claim"].startswith("prometheus-kube-prometheus-stack-prometheus-db")

    def test_renamed_claim_requires_review(self) -> None:
        """The historical claim cannot authorize an ambiguous recovery."""
        new = volume("socrat-5", "metrics-s5-tsdb-prometheus-kube-prometheus-stack-prometheus-0")
        old = volume("socrat-0")
        for claims in ([new], [old, new], [new, old]):
            decision = RELOCATE.evaluate(
                {"desired": "socrat-0", "pods": [], "volumes": claims, "relocate": True}
            )
            assert decision["action"] == "refuse"

    def test_ready_consumer_on_reviewed_claim(self) -> None:
        """Only a consistent live consumer can attest the relocated placement."""
        ns = "cattle-monitoring-system"
        name = "metrics-s5-tsdb-prometheus-kube-prometheus-stack-prometheus-0"
        pv = volume("socrat-5", name)
        pv["spec"]["claimRef"]["namespace"] = ns
        pv["status"] = {"phase": "Bound"}
        p = pod("socrat-5")
        p["metadata"]["namespace"] = ns
        p["spec"]["volumes"] = [{"persistentVolumeClaim": {"claimName": name}}]
        p["status"] = {"conditions": [{"type": "Ready", "status": "True"}]}
        payload = {
            "desired": "socrat-5",
            "template": "metrics-s5-tsdb",
            "pods": [p],
            "volumes": [pv],
        }
        assert RELOCATE.evaluate(payload)["action"] == "proceed"
        drifts: tuple[dict[str, object], ...] = (
            {"desired": "socrat-0"},
            {"pods": []},
            {"volumes": []},
            {"template": "other"},
        )
        for drift in drifts:
            assert RELOCATE.evaluate(payload | drift)["action"] == "refuse"

    def test_monitoring_roles_do_not_delete_history(self) -> None:
        """Monitoring roles do not delete history."""
        root = Path(__file__).resolve().parents[3]
        stack = (root / "ansible/roles/monitoring_stack/tasks/main.yml").read_text()
        thanos = (root / "ansible/roles/monitoring_thanos/tasks/main.yml").read_text()
        assert "delete, pvc" not in stack
        assert "delete, pod" not in stack
        assert "state: absent" not in thanos
        assert "      - delete" not in thanos

    def test_grafana_volume_is_not_selected(self) -> None:
        """Grafana volume is not selected."""
        grafana = volume("socrat-1", claim="kube-prometheus-stack-grafana")
        decision = RELOCATE.evaluate(
            {"desired": "socrat-0", "relocate": True, "pods": [], "volumes": [grafana]}
        )
        assert decision["action"] == "proceed"
        assert decision["claim"] is None


class ScrapeGuardTests(unittest.TestCase):
    """Verify scrape interval and memory limits pass the guard."""

    def test_five_second_scrape_and_eight_gib_limit_pass(self) -> None:
        """Five second scrape and eight gib limit pass."""
        document = {
            "items": [
                {
                    "spec": {
                        "scrapeInterval": "5s",
                        "resources": {"limits": {"memory": "8Gi"}},
                    }
                }
            ]
        }
        assert GUARD.problems(document) == []

    def test_old_prometheus_is_rejected(self) -> None:
        """Old prometheus is rejected."""
        document = {
            "items": [
                {
                    "spec": {
                        "scrapeInterval": "30s",
                        "resources": {"limits": {"memory": "3Gi"}},
                    }
                }
            ]
        }
        guard_problems = 2
        assert len(GUARD.problems(document)) == guard_problems

    def test_missing_prometheus_is_rejected(self) -> None:
        """Missing prometheus is rejected."""
        assert GUARD.problems({"items": []}) == ["Prometheus is not installed"]


if __name__ == "__main__":
    unittest.main()


class EffectiveMemoryGuardTests(unittest.TestCase):
    """Check the effective memory guard across spec and runtime limits."""

    def documents(
        self, spec_limit: str = "8Gi", runtime_limit: str = "8Gi"
    ) -> tuple[dict[str, object], dict[str, object]]:
        """Build spec and runtime limit documents."""
        cr: dict[str, object] = {
            "items": [
                {
                    "spec": {
                        "scrapeInterval": "5s",
                        "resources": {"limits": {"memory": "8Gi"}},
                    }
                }
            ]
        }
        pods: dict[str, object] = {
            "items": [
                {
                    "spec": {
                        "containers": [
                            {
                                "name": "prometheus",
                                "resources": {"limits": {"memory": spec_limit}},
                            }
                        ]
                    },
                    "status": {
                        "phase": "Running",
                        "containerStatuses": [
                            {
                                "name": "prometheus",
                                "ready": True,
                                "resources": {"limits": {"memory": runtime_limit}},
                            }
                        ],
                    },
                }
            ]
        }
        return cr, pods

    def test_eight_gib_cr_cannot_hide_three_gib_admission(self) -> None:
        """Eight gib cr cannot hide three gib admission."""
        assert GUARD.problems(*self.documents("3Gi", "3Gi"))

    def test_resize_spec_without_effective_runtime_is_not_acceptance(self) -> None:
        """Resize spec without effective runtime is not acceptance."""
        assert GUARD.problems(*self.documents("8Gi", "3Gi"))

    def test_eight_gib_effective_runtime_passes(self) -> None:
        """Eight gib effective runtime passes."""
        assert GUARD.problems(*self.documents()) == []

    def test_missing_runtime_does_not_pass(self) -> None:
        """Missing runtime does not pass."""
        cr, _ = self.documents()
        assert GUARD.problems(cr, {"items": []})
