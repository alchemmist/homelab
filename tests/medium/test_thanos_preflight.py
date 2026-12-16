"""Check passive vetoes against incomplete, stale and changing Kubernetes responses."""

import json
from datetime import UTC, datetime
from unittest.mock import patch

import pytest

from scripts.thanos_migration import preflight

NOW = 1800000000


def stamp(age: int) -> str:
    return datetime.fromtimestamp(NOW - age, UTC).isoformat()


@pytest.mark.parametrize(
    ("age", "amount", "expected"),
    [
        (0, preflight.SOURCE_FLOOR, True),
        (1, preflight.SOURCE_FLOOR - 1, False),
        (-1, preflight.SOURCE_FLOOR, False),
        (9, preflight.SOURCE_FLOOR, False),
    ],
)
def test_source_floor_uses_observation_time(age: int, amount: int, expected: bool) -> None:
    stats = {"node": {"nodeName": "socrat-1", "fs": {"availableBytes": amount, "time": stamp(age)}}}
    with patch.object(preflight, "_get", return_value=stats), patch("time.time", return_value=NOW):
        assert preflight.disk() is expected


def test_repeated_failure_and_truncated_list_veto() -> None:
    metadata = {"resourceVersion": "23"}
    series = {"lastObservedTime": stamp(1)}
    event = {
        "involvedObject": {"name": "netbird-relay-home-test"},
        "lastTimestamp": stamp(7200),
        "series": series,
    }
    result = {"kind": "EventList", "metadata": metadata, "items": [event]}
    with patch.object(preflight, "_get", return_value=result), patch("time.time", return_value=NOW):
        assert not preflight.probes()
        series["lastObservedTime"] = stamp(1801)
        assert preflight.probes()
        metadata["continue"] = "more"
        assert not preflight.probes()


def test_old_success_does_not_hide_failed_inventory() -> None:
    status = {"lastScheduleTime": stamp(150), "lastSuccessfulTime": stamp(120)}
    rows = [
        {"metadata": {"name": name}, "status": dict(status), "spec": {}} for name in preflight.CRONS
    ]
    with (
        patch.object(preflight, "_get", return_value={"items": rows}),
        patch("time.time", return_value=NOW),
    ):
        assert preflight.scheduled_reads()
        rows[-1]["status"]["lastSuccessfulTime"] = stamp(900)
        assert not preflight.scheduled_reads()


def test_unknown_inputs_never_publish_or_expose_errors(capsys: pytest.CaptureFixture[str]) -> None:
    with patch.object(preflight, "_get", side_effect=TimeoutError("private")):
        assert preflight.main() == 1
    output = capsys.readouterr()
    assert "private" not in output.out + output.err
    report = json.loads(output.out)
    assert report["authorized"] is False
    assert not any(report["checks"].values())
    assert "api_write" in report["missing"]


def test_replica_status_requires_both_current_rollouts() -> None:
    expected = {"netbird-relay-home": 1, "netbird-relay-vps": 1}
    rows = [
        {
            "metadata": {"name": name, "namespace": "identity", "generation": 4},
            "spec": {"replicas": 1},
            "status": {
                "replicas": 1,
                "readyReplicas": 1,
                "updatedReplicas": 1,
                "availableReplicas": 1,
                "observedGeneration": 4,
            },
        }
        for name in expected
    ]
    with patch.object(preflight, "_get", return_value={"items": rows}):
        assert preflight._deployed(expected)
        assert isinstance(rows[1]["status"], dict)
        rows[1]["status"]["observedGeneration"] = 3
        assert not preflight._deployed(expected)
        rows[1] = rows[0]
        assert not preflight._deployed(expected)
        rows.pop()
        assert not preflight._deployed(expected)


def test_cnpg_primary_transition_or_archiving_failure_veto() -> None:
    names = [f"pg-critical-{i}" for i in range(1, 4)]
    conditions = [
        {"type": kind, "status": "True"}
        for kind in ("Initialized", "ConsistentSystemID", "Ready", "ContinuousArchiving")
    ]
    status = {
        "instances": 3,
        "readyInstances": 3,
        "instancesStatus": {"healthy": names},
        "currentPrimary": names[0],
        "targetPrimary": names[0],
        "conditions": conditions,
    }
    cluster = {
        "metadata": {"namespace": "postgres", "name": "pg-critical"},
        "spec": {"instances": 3},
        "status": status,
    }
    with patch.object(preflight, "_get", return_value=cluster):
        assert preflight.database_status()
        status["instancesStatus"] = {"healthy": [names[0], names[1], []]}
        assert not preflight.database_status()
        status["instancesStatus"] = {"healthy": names}
        status["targetPrimary"] = names[1]
        assert not preflight.database_status()
        status["targetPrimary"] = names[0]
        conditions[-1]["status"] = "Unknown"
        assert not preflight.database_status()


def test_peer_latency_tracks_current_voters_not_retired_ids() -> None:
    ids = {"socrat-0": "aa", "socrat-2": "bb", "socrat-4": "cc"}
    members = [
        {"metric": {"node": node, "server_id": key}, "value": [NOW, str(NOW - 2)]}
        for node, key in ids.items()
    ]
    paths = [
        {"metric": {"node": src, "To": key}, "value": [NOW, "0.04"]}
        for src in ids
        for dst, key in ids.items()
        if src != dst
    ]
    retired = {"metric": {"node": "socrat-2", "To": "dd"}, "value": [NOW, "NaN"]}
    rows = members + paths + [retired]
    result = {"status": "success", "data": {"resultType": "vector", "result": rows}}
    with patch.object(preflight, "_get", return_value=result), patch("time.time", return_value=NOW):
        assert preflight.peer_latency()
        for value in ("0.25", "NaN", "-1"):
            paths[0]["value"] = [NOW, value]
            assert not preflight.peer_latency()
        paths[0]["value"] = [NOW, "0.04"]
        rows.append(paths[0])
        assert not preflight.peer_latency()
        rows.pop()
        members[0]["value"] = [NOW, str(NOW - 9)]
        assert not preflight.peer_latency()
        members[0]["value"] = [NOW, str(NOW - 2)]
        rows.remove(paths[0])
        assert not preflight.peer_latency()


def test_stream_only_reserve_never_relaxes_bulk_floor(capsys: pytest.CaptureFixture[str]) -> None:
    floor = 35 * preflight.GIB
    history = [[NOW - age, str(floor)] for age in range(3595, -1, -5)]
    result = {
        "status": "success",
        "data": {"resultType": "matrix", "result": [{"values": history}]},
    }
    fs = {"availableBytes": floor, "time": stamp(0)}
    stats = {"node": {"nodeName": "socrat-1", "fs": fs}}
    with (
        patch.object(preflight, "_get", side_effect=[result, stats, stats]),
        patch("time.time", return_value=NOW),
    ):
        assert preflight.comparison_disk()
        assert not preflight.disk()
    with (
        patch.object(preflight, "comparison_disk", return_value=True),
        patch.object(preflight, "_get", side_effect=TimeoutError),
    ):
        assert preflight.main() == 1
    report = json.loads(capsys.readouterr().out)
    assert report["comparison_source_disk_only"] is True
    assert report["checks"]["disk_budget"] is report["authorized"] is False


@pytest.mark.parametrize(
    "bad",
    [
        "low",
        "stale",
        "future",
        "gap",
        "drop",
        "kubelet",
        "old",
        "duplicate",
        "empty",
        "warning",
        "invalid",
        "wrong-node",
    ],
)
def test_comparison_source_veto(bad: str) -> None:
    free = 40 * preflight.GIB
    history: list[list[object]] = [[NOW - age, str(free)] for age in range(3595, -1, -5)]
    series = [{"values": history}]
    result: dict[str, object] = {
        "status": "success",
        "data": {"resultType": "matrix", "result": series},
    }
    fs = {"availableBytes": free, "time": stamp(0)}
    stats = {"node": {"nodeName": "socrat-1", "fs": fs}}
    if bad == "low":
        fs["availableBytes"] = preflight.STREAM_FLOOR - 1
    elif bad == "stale":
        del history[-2:]
    elif bad == "future":
        history[-1][0] = NOW + 1
    elif bad == "gap":
        del history[4:10]
    elif bad == "drop":
        history[22][1] = str(free - preflight.GIB)
    elif bad == "kubelet":
        fs["availableBytes"] = free - preflight.GIB
    elif bad == "old":
        fs["time"] = stamp(9)
    elif bad == "duplicate":
        series *= 2
    elif bad == "empty":
        history.clear()
    elif bad == "warning":
        result["warnings"] = ["partial"]
    elif bad == "invalid":
        history[-1][1] = "NaN"
    else:
        stats["node"]["nodeName"] = "socrat-5"
    with (
        patch.object(preflight, "_get", side_effect=[result, stats]),
        patch("time.time", return_value=NOW),
    ):
        assert not preflight._sample(preflight.comparison_disk)


def test_history_window_uses_query_time_but_freshness_uses_completion() -> None:
    free = 40 * preflight.GIB
    rows: list[object] = [[NOW - age, str(free)] for age in range(3599, 0, -5)]
    assert preflight._history_safe(rows, NOW, NOW + 3, free)
    assert not preflight._history_safe(rows, NOW, NOW + 5, free)
