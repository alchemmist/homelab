"""Tests for OpenTelemetry operational replay handling."""

import base64
import copy
import importlib.util
import unittest
from itertools import pairwise
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[3]
FIXTURE_ROWS = 9
FIXTURE_CADENCE_SECONDS = 5
FIXTURE_LOG_RECORDS = 24


def mapping(target: object) -> "dict[str, object]":
    """Narrow one replay JSON object or refuse the malformed document."""
    if not isinstance(target, dict):
        failure = "replay document member must be a JSON object"
        raise TypeError(failure)
    return target


def sequence(target: object) -> "list[object]":
    """Narrow one replay JSON array or refuse the malformed document."""
    if not isinstance(target, list):
        failure = "replay document member must be a JSON array"
        raise TypeError(failure)
    return target


def module() -> ModuleType:
    """Test behavior for module."""
    spec = importlib.util.spec_from_file_location(
        "ops_replay", ROOT / "ansible/scripts/otel-operational-replay.py"
    )
    if spec is None or spec.loader is None:
        failure = "ops replay module spec could not be loaded"
        raise ImportError(failure)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


class OperationalReplayTests(unittest.TestCase):
    """Replay operational telemetry fixtures and check exact counts."""

    def test_exact_fixture_counts_cadence_and_unique_native_ids(self) -> None:
        """Exact fixture counts cadence and unique native ids."""
        helper = module()
        metrics, logs, traces, expected, ids = helper.fixtures(1793536000 * 10**9)
        assert len(expected) == FIXTURE_ROWS
        assert all(b[0] - a[0] == FIXTURE_CADENCE_SECONDS for a, b in pairwise(expected))
        assert len(logs["resourceLogs"][0]["scopeLogs"][0]["logRecords"]) == (FIXTURE_LOG_RECORDS)
        assert len(helper.trace_records(traces)) == FIXTURE_ROWS
        assert len(ids) == FIXTURE_ROWS
        points = metrics["resourceMetrics"][0]["scopeMetrics"][0]["metrics"][0]["gauge"][
            "dataPoints"
        ]
        assert [int(p["timeUnixNano"]) // 10**6 for p in points] == [
            int(p[0] * 1000) for p in expected
        ]

    def test_matrix_requires_exact_values_timestamps_multiplicity_and_no_partial(
        self,
    ) -> None:
        """Matrix requires exact values timestamps multiplicity and no partial."""
        helper = module()
        expected = [[1, "0"], [6, "1"]]
        data = {
            "status": "success",
            "data": {"resultType": "matrix", "result": [{"values": expected}]},
        }
        assert helper.check_metrics(data, expected)
        for kind in ["extra-point", "extra-series", "timestamp", "warnings"]:
            changed = copy.deepcopy(data)
            results = sequence(mapping(changed["data"])["result"])
            values = sequence(mapping(results[0])["values"])
            if kind == "extra-point":
                values.append([7, "1"])
            if kind == "extra-series":
                results.append({"values": expected})
            if kind == "timestamp":
                sequence(values[1])[0] = 7
            if kind == "warnings":
                changed["warnings"] = ["partial"]
            assert not helper.check_metrics(changed, expected)

    def test_rollback_candidate_changes_only_batch_timeout_preserving_queues_and_tls(
        self,
    ) -> None:
        """Rollback candidate changes only batch timeout preserving queues and tls."""
        import json

        original: dict[str, object] = {
            "processors": {"batch/metrics": {"timeout": "1s", "send_batch_size": 2}},
            "exporters": {
                "otlp_http/metrics": {
                    "tls": {"ca_file": "/isolated/ca.crt"},
                    "sending_queue": {"storage": "file_storage"},
                }
            },
        }
        encoded = json.dumps(original).encode()
        changed = mapping(json.loads(module().rollback_candidate(encoded)))
        assert mapping(mapping(original["processors"])["batch/metrics"])["timeout"] == "1s"
        changed_processors = mapping(mapping(changed["processors"])["batch/metrics"])
        assert changed_processors["timeout"] == "2s"
        changed_processors["timeout"] = "1s"
        assert changed == original

    def test_native_trace_json_hex_and_base64(self) -> None:
        """Native trace json hex and base64."""
        helper = module()
        trace = "12" * 16
        for identity in [trace, base64.b64encode(bytes.fromhex(trace)).decode()]:
            assert helper.trace_records(
                {"traceId": identity, "spanId": "34" * 8, "name": "fixture"}
            ) == [(trace, "fixture")]


def test_incomplete_recovery_responses_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Incomplete recovery responses are retried instead of trusted."""
    helper = module()
    monkeypatch.setattr(
        helper, "replay_request", lambda *_: {"status": "success", "data": {"resultType": "matrix"}}
    )
    report: dict[str, object] = {}
    assert not helper.replay_recovered(None, report, "metrics", "logs", [], set())
    assert mapping(report["lastRecoveryCounts"])["logRecords"] == 0
