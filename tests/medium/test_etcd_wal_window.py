"""Exercise the passive voter sampler without invoking SSH or opening sockets."""

import importlib.util
from pathlib import Path
from unittest.mock import patch

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "tools/rehearsals/etcd-wal-window.py"
SPEC = importlib.util.spec_from_file_location("wal_window", SCRIPT)
assert SPEC and SPEC.loader
WAL = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(WAL)


def _metrics(n: int) -> list[str]:
    return [
        "process_start_time_seconds 123.45",
        "etcd_server_has_leader 1",
        "etcd_server_leader_changes_seen_total 3",
        f"etcd_server_proposals_committed_total {n + 1}",
        f"etcd_server_proposals_applied_total {n}",
        "etcd_server_proposals_failed_total 3",
        f'etcd_disk_wal_fsync_duration_seconds_bucket{{le="0.016"}} {n}',
        f'etcd_disk_wal_fsync_duration_seconds_bucket{{le="+Inf"}} {n}',
        f"etcd_disk_wal_fsync_duration_seconds_count {n}",
    ]


@pytest.mark.parametrize("node", ["socrat-0", "socrat-2", "socrat-4"])
def test_current_voters(node: str) -> None:
    with (
        patch.object(WAL.socket, "gethostname", return_value=node),
        patch.object(WAL, "HTTPConnection") as client,
    ):
        response = client.return_value.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.read.side_effect = ["\n".join(_metrics(n)).encode() for n in (10, 110)]
        summary = WAL.summarize(WAL.sample(), WAL.sample())
    client.assert_called_with("127.0.0.1", 2381, timeout=5)
    client.return_value.request.assert_called_with("GET", "/metrics")
    assert summary == {
        "observations": 100,
        "committed_delta": 100,
        "applied_delta": 100,
        "failed_delta": 0,
        "p95_upper_ms": 16,
        "p99_upper_ms": 16,
        "max_upper_ms": 16,
        "leader_at_both_ends": True,
        "leader_changes": 0,
    }


@pytest.mark.parametrize("node", ["socrat-1", "socrat-3", "socrat-5", "other"])
def test_non_voter_refused_before_connect(node: str) -> None:
    with (
        patch.object(WAL.socket, "gethostname", return_value=node),
        patch.object(WAL, "HTTPConnection") as client,
        pytest.raises(ValueError, match="not a current"),
    ):
        WAL.sample()
    client.assert_not_called()


@pytest.mark.parametrize(
    "metric",
    [
        "process_start_time_seconds",
        "etcd_server_proposals_committed_total",
        "etcd_server_proposals_applied_total",
        "etcd_server_proposals_failed_total",
        "etcd_server_leader_changes_seen_total",
    ],
)
def test_discontinuous_window(metric: str) -> None:
    with patch.object(WAL, "local_metrics", side_effect=[_metrics(10), _metrics(110)]):
        first, second = WAL.sample(), WAL.sample()
    second[1][metric] = 0
    with pytest.raises(ValueError):
        WAL.summarize(first, second)


@pytest.mark.parametrize("index", [0, 1])
def test_missing_progress(index: int) -> None:
    with patch.object(WAL, "local_metrics", side_effect=[_metrics(10), _metrics(110)]):
        samples = WAL.sample(), WAL.sample()
    del samples[index][1][WAL.PROGRESS[0]]
    with pytest.raises(ValueError, match="invalid progress"):
        WAL.summarize(*samples)


def test_large_counter_increment() -> None:
    start = 2**53
    with patch.object(WAL, "local_metrics", side_effect=[_metrics(start), _metrics(start + 1)]):
        result = WAL.summarize(WAL.sample(), WAL.sample())
    assert result["committed_delta"] == result["applied_delta"] == result["observations"] == 1
    assert WAL.parse_counter("9.007199254740993e15") == start + 1


@pytest.mark.parametrize("raw", ["+Inf", "NaN", "0.5", "bad", "1e1000"])
def test_invalid_counter(raw: str) -> None:
    with pytest.raises(ValueError, match="invalid counter"):
        WAL.parse_counter(raw)


def test_duplicate_boundary() -> None:
    lines = [*_metrics(10), 'etcd_disk_wal_fsync_duration_seconds_bucket{le="0.0160"} 3']
    with (
        patch.object(WAL, "local_metrics", return_value=lines),
        pytest.raises(ValueError, match="duplicate histogram"),
    ):
        WAL.sample()


def test_cli_rejects_non_voter_before_timing() -> None:
    with (
        patch.object(WAL.socket, "gethostname", return_value="socrat-1"),
        patch.object(WAL.time, "time") as clock,
        pytest.raises(SystemExit, match="not a current"),
    ):
        WAL.main()
    clock.assert_not_called()


def test_failed_proposals_visible_despite_progress() -> None:
    with patch.object(WAL, "local_metrics", side_effect=[_metrics(10), _metrics(110)]):
        first, second = WAL.sample(), WAL.sample()
    second[1]["etcd_server_proposals_failed_total"] += 2
    result = WAL.summarize(first, second)
    assert result["failed_delta"] == 2
    assert result["leader_at_both_ends"] and result["applied_delta"] == 100


def test_duplicate_failure_counter_is_ambiguous() -> None:
    lines = [*_metrics(10), "etcd_server_proposals_failed_total 0"]
    with (
        patch.object(WAL, "local_metrics", return_value=lines),
        pytest.raises(ValueError, match="duplicate voter scalar"),
    ):
        WAL.sample()
