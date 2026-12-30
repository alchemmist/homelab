"""Exercise preview evidence without a cluster or registry."""

import json
import runpy
from pathlib import Path
from types import SimpleNamespace
from typing import NotRequired, TypedDict
from unittest.mock import Mock, patch

import pytest
import yaml

NAME = "monori-pr-824"
DIGEST = "sha256:" + "a" * 64
IMAGE = f"harbor.socrat.alchemmist.xyz/monori-beta/{NAME}@{DIGEST}"
META = {"name": NAME, "uid": "service-id", "generation": 3}


class Status(TypedDict):
    """Mutable pod observations for rollout transitions."""

    conditions: list[dict[str, str]]
    containerStatuses: list[dict[str, str | bool]]


class Pod(TypedDict):
    """Synthetic Kubernetes response with optional runtime state."""

    metadata: dict[str, object]
    status: NotRequired[Status]


def pod(uid: str = "pod-id", image: str = IMAGE, owner: str = "service-id") -> Pod:
    """One ready app container with an observed runtime image."""
    return {
        "metadata": {"uid": uid, "labels": {"platform.kosm.io/service-uid": owner}},
        "status": {
            "conditions": [{"type": "Ready", "status": "True"}],
            "containerStatuses": [
                {"name": "app", "ready": True, "imageID": image, "containerID": "runtime-id"},
            ],
        },
    }


@pytest.fixture
def observer() -> SimpleNamespace:
    """Load the mounted script without a Kubernetes CA."""
    with patch("ssl.create_default_context"):
        return SimpleNamespace(**runpy.run_path("deploy/monori-beta/config/rollout.py"))


def test_replica_identity(observer: SimpleNamespace) -> None:
    workload = observer.workload
    first = pod()
    second = pod("second", "docker-pullable://" + IMAGE)
    observed = workload(META, IMAGE, [first, second], 10)
    assert observed == {"digest": DIGEST, "sample": 10, "generation": observed["generation"]}
    assert len(observed["generation"]) == 64
    assert workload(META, IMAGE, [second, first, pod(owner="other")], 11) == observed | {
        "sample": 11
    }
    assert workload(META, IMAGE, [first], 10) != observed
    assert workload(META | {"generation": 4}, IMAGE, [first, second], 10) != observed
    first["status"]["containerStatuses"][0]["containerID"] = "restarted"
    assert workload(META, IMAGE, [first, second], 10) != observed


def test_missing_or_mixed_replicas(observer: SimpleNamespace) -> None:
    workload = observer.workload
    assert workload(META, IMAGE, [pod(owner="other")], 10) is None
    wrong = IMAGE.replace(NAME, "monori-pr-825")
    assert workload(META, wrong, [pod(image=wrong)], 10) is None
    for image in (wrong, DIGEST, IMAGE[:-1] + "b", ""):
        assert workload(META, IMAGE, [pod(), pod("second", image)], 10) is None
    terminating, pending, starting, unready, ambiguous = (pod("second") for _ in range(5))
    terminating["metadata"]["deletionTimestamp"] = "now"
    pending.pop("status")
    starting["status"]["conditions"] = []
    unready["status"]["containerStatuses"][0]["ready"] = False
    ambiguous["status"]["containerStatuses"] *= 2
    for other in (terminating, pending, starting, unready, ambiguous):
        assert workload(META, IMAGE, [pod(), other], 10) is None


@pytest.mark.parametrize("mode", ["healthy", "denied", "stale", "degraded"])
def test_refresh_retains_legacy_readiness(observer: SimpleNamespace, mode: str) -> None:
    app = {"sync": {"status": "Synced"}, "health": {"status": "Healthy"}}
    if mode == "degraded":
        app["health"]["status"] = "Degraded"
    service = {
        "metadata": META | {"annotations": {"monori.alchemmist.xyz/head-sha": "b" * 40}},
        "spec": {"image": IMAGE},
        "status": {
            "current": {"image": IMAGE},
            "observedGeneration": 2 if mode == "stale" else 3,
            "postgresReady": True,
            "phase": "Ready",
        },
    }
    api = Mock(
        side_effect=[
            {"status": app},
            {"items": [service]},
            OSError() if mode == "denied" else {"items": [pod()]},
        ]
    )
    refresh = observer.refresh
    with (
        patch.dict(refresh.__globals__, read=api),
        patch("time.sleep", side_effect=StopIteration),
        pytest.raises(StopIteration),
    ):
        refresh()
    api.assert_called_with(
        "api/v1/namespaces/monori-beta/pods?labelSelector=platform.kosm.io/service-uid"
    )
    record = observer.Cache.snapshot[1][NAME]
    assert record["ready"] == (mode != "stale")
    assert record["sha"] == "b" * 40
    if mode == "healthy":
        assert record["workload"]["digest"] == DIGEST
        assert record["workload"]["sample"] > 0
    else:
        assert record.get("workload") is None
    assert all(value not in json.dumps(record) for value in ("runtime-id", "service-id", "pod-id"))


def test_observer_permissions() -> None:
    docs = yaml.safe_load_all(Path("deploy/monori-beta/rollout.yaml").read_text())
    roles = [doc for doc in docs if doc["kind"] == "Role"]
    rules = [
        (role["metadata"]["namespace"], rule)
        for role in roles
        for rule in role["rules"]
        if "" in rule["apiGroups"]
    ]
    assert rules == [("monori-beta", {"apiGroups": [""], "resources": ["pods"], "verbs": ["list"]})]
