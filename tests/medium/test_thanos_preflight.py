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
