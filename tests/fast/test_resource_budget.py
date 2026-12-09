"""Check the read-only resource budget calculator with synthetic fixtures."""

import copy
import importlib.util
import unittest
from pathlib import Path
from typing import NotRequired, TypedDict

import pytest

PATH = Path(__file__).resolve().parents[2] / "scripts/check-resource-budget.py"
SPEC = importlib.util.spec_from_file_location("resource_budget", PATH)
assert SPEC is not None
assert SPEC.loader is not None
BUDGET = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BUDGET)


class _Resources(TypedDict):
    """Container request/limit quantity maps of the synthetic pod."""

    requests: dict[str, str]
    limits: NotRequired[dict[str, str]]


class _Container(TypedDict):
    """Synthetic workload container consumed by the budget calculator."""

    name: str
    resources: _Resources
    restartPolicy: NotRequired[str]


class _PodSpec(TypedDict):
    """Pod spec fields exercised by the effective-request rules."""

    nodeName: NotRequired[str]
    containers: list[_Container]
    initContainers: NotRequired[list[_Container]]
    resources: NotRequired[dict[str, dict[str, str]]]
    overhead: NotRequired[dict[str, str]]


class _FixturePod(TypedDict):
    """Mutable pod fixture passed through every budget scenario."""

    metadata: dict[str, object]
    spec: _PodSpec
    status: dict[str, str]


class _ProfileContainer(TypedDict):
    """Budget profile entry describing one application container."""

    requests: dict[str, str]
    removeCpuLimit: NotRequired[bool]


class _Profile(TypedDict):
    """Budget profile that matches synthetic pods by owner and pattern."""

    namespace: str
    ownerKind: str
    ownerPattern: str
    containers: dict[str, _ProfileContainer]


def container(
    name: str = "app", cpu: str = "100m", memory: str = "128Mi", **kwargs: object
) -> _Container:
    """Build one typed pod container with optionally pinned restartPolicy."""
    value: _Container = {
        "name": name,
        "resources": {"requests": {"cpu": cpu, "memory": memory}},
    }
    if "restartPolicy" in kwargs:
        value["restartPolicy"] = str(kwargs["restartPolicy"])
    return value


def pod() -> _FixturePod:
    return {
        "metadata": {
            "namespace": "test",
            "name": "app-123",
            "ownerReferences": [{"controller": True, "kind": "ReplicaSet", "name": "app-hash"}],
        },
        "spec": {"nodeName": "node", "containers": [container()]},
        "status": {"phase": "Running"},
    }


def profiles() -> list[_Profile]:
    return [
        {
            "namespace": "test",
            "ownerKind": "ReplicaSet",
            "ownerPattern": "^app-.*$",
            "containers": {
                "app": {
                    "requests": {
                        "cpu": "200m",
                        "memory": "256Mi",
                        "ephemeral-storage": "32Mi",
                    },
                    "removeCpuLimit": True,
                }
            },
        }
    ]


def nodes() -> list[dict[str, object]]:
    return [
        {
            "metadata": {"name": "node"},
            "status": {
                "allocatable": {
                    "cpu": "4",
                    "memory": "2Gi",
                    "ephemeral-storage": "10Gi",
                }
            },
        }
    ]


class BudgetTests(unittest.TestCase):
    """Check synthetic resource-budget behavior."""

    def test_quantities(self) -> None:
        """Keep equivalent quantity spellings and reject invalid ones."""
        for first, second in [
            ("1", "1000m"),
            ("1Gi", "1024Mi"),
            ("1e3", "1k"),
            ("1E", "1000000000000000000"),
            ("1u", "1000n"),
        ]:
            assert BUDGET.quantity(first) == BUDGET.quantity(second)
        for invalid, message in [
            ("-1", "Negative resource quantity"),
            ("abc", "Invalid resource quantity"),
            ("3MM", "Invalid resource quantity"),
        ]:
            with pytest.raises(ValueError, match=message):
                BUDGET.quantity(invalid)

    def test_ordered_init_sidecars(self) -> None:
        """Keep sidecar CPU in the effective total without double counting."""
        value = pod()
        value["spec"]["initContainers"] = [
            container("first", "3"),
            container("sidecar", "2", restartPolicy="Always"),
            container("last", "2"),
        ]
        forward_total_cpu = 4
        assert BUDGET.effective_requests(value)["cpu"] == forward_total_cpu
        value["spec"]["initContainers"].reverse()
        reversed_total_cpu = 5
        assert BUDGET.effective_requests(value)["cpu"] == reversed_total_cpu

    def test_regular_init_max_not_sum(self) -> None:
        """Keep regular init CPU as the maximum, not the sum."""
        value = pod()
        value["spec"]["initContainers"] = [container("a", "1"), container("b", "2")]
        expected_max_cpu = 2
        assert BUDGET.effective_requests(value)["cpu"] == expected_max_cpu

    def test_sidecars_added_to_running_containers(self) -> None:
        """Add an always-restart sidecar to the running container requests."""
        value = pod()
        value["spec"]["initContainers"] = [container("sidecar", "2", restartPolicy="Always")]
        assert BUDGET.effective_requests(value)["cpu"] == BUDGET.quantity("2.1")

    def test_overhead_and_pod_resources(self) -> None:
        """Replace pod-level requests and keep overhead in the total."""
        value = pod()
        value["spec"]["resources"] = {"requests": {"cpu": "2"}}
        value["spec"]["overhead"] = {"cpu": "250m", "memory": "1Mi"}
        result = BUDGET.effective_requests(value)
        assert result["cpu"] == BUDGET.quantity("2.25")
        assert result["memory"] == BUDGET.quantity("129Mi")

    def test_current_and_proposed_budget(self) -> None:
        """Keep the current and proposed totals for the synthetic node."""
        result = BUDGET.budget([pod()], nodes(), profiles())
        assert result["ok"]
        assert result["nodes"]["node"]["current_requests"]["cpu"] == BUDGET.quantity("100m")
        assert result["nodes"]["node"]["proposed_remaining"]["memory"] == BUDGET.quantity("1792Mi")

    def test_over_capacity_fails(self) -> None:
        """Fail when proposed memory exceeds allocatable capacity."""
        expected = profiles()
        expected[0]["containers"]["app"]["requests"]["memory"] = "3Gi"
        result = BUDGET.budget([pod()], nodes(), expected)
        assert not result["ok"]
        assert "exceed allocatable memory" in result["errors"][0]

    def test_ambiguous_unmatched_fail(self) -> None:
        """Fail closed for no profile, duplicate profiles, and uncovered containers."""
        for expected in [[], profiles() * 2]:
            assert not BUDGET.budget([pod()], nodes(), expected)["ok"]
        value = pod()
        value["spec"]["initContainers"] = [container("uncovered")]
        assert "unmatched container" in BUDGET.budget([value], nodes(), profiles())["errors"][0]

    def test_completed_pods_excluded(self) -> None:
        """Exclude a succeeded pod from the budget."""
        value = pod()
        value["status"]["phase"] = "Succeeded"
        assert BUDGET.budget([value], nodes(), [])["ok"]

    def test_unassigned_reported_not_charged(self) -> None:
        """Report a pod without a node and do not charge that node."""
        value = pod()
        value["spec"].pop("nodeName")
        result = BUDGET.budget([value], nodes(), profiles())
        assert len(result["unassigned"]) == 1
        assert result["nodes"]["node"]["pods"] == 0

    def test_profile_preserves_custom_resources_and_input(self) -> None:
        """Keep custom limit keys and leave the input pod unchanged."""
        value = pod()
        value["spec"]["containers"][0]["resources"]["limits"] = {
            "cpu": "2",
            "nvidia.com/gpu": "1",
        }
        original = copy.deepcopy(value)
        changed = BUDGET.proposed_pod(value, profiles())
        assert changed["spec"]["containers"][0]["resources"]["limits"] == {"nvidia.com/gpu": "1"}
        assert value == original

    def test_invalid_profile_requests_fail(self) -> None:
        """Reject negative, zero, and non-quantity profile requests."""
        for invalid, message in [
            ("-1", "Negative resource quantity"),
            ("0", "Profile requires positive"),
            ("invalid", "Invalid resource quantity"),
        ]:
            expected = profiles()
            expected[0]["containers"]["app"]["requests"]["cpu"] = invalid
            with pytest.raises(ValueError, match=message):
                BUDGET.budget([pod()], nodes(), expected)

    def test_unknown_node_fails(self) -> None:
        """Fail when the pod names a node that is not in the inventory."""
        assert not BUDGET.budget([pod()], [], profiles())["ok"]


if __name__ == "__main__":
    unittest.main()
