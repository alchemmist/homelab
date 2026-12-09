"""Offline model-only projection: originals/references/budgets never rewritten.

Pinned context-projection budgets are exercised by these
tests.
"""

import copy
import json
import unittest
from typing import TYPE_CHECKING, Protocol, cast
from unittest.mock import Mock

import pytest
import test_triage as fixture

if TYPE_CHECKING:
    from services.spi.backend.analysis_context import (
        compact_analysis_context,
        project_metric_series,
    )
else:
    from analysis_context import compact_analysis_context, project_metric_series
if TYPE_CHECKING:
    from services.spi.backend.core import REPORT_SCHEMA, Failure, digest
else:
    from core import REPORT_SCHEMA, Failure, digest
if TYPE_CHECKING:
    from services.spi.backend.integrations import Model
else:
    from integrations import Model
FIXTURE_SERIES_COUNT = 100
TRUNCATED_SERIES_COUNT = 7
METADATA_BUDGET_CAP = 30000
PEAK_SERIES_MAXIMUM = 9999
CONTEXT_BOUND_LIMIT = 300


def context() -> dict[str, object]:
    """Build the full offline analysis-context fixture around a metric query."""
    return {
        "alert": fixture.event(),
        "preliminary_match": {"candidates": [{"number": 16, "body": "Existing report."}]},
        "evidence": {
            "queries": [
                {
                    "source": "prometheus_metrics",
                    "path": "/api/datasources/proxy/uid/prometheus/api/v1/query_range",
                    "parameters": {"query": "fixture_metric"},
                    "result": {
                        "format": "observed_metric_summary_v1",
                        "series": [
                            {
                                "labels": {"id": "unit-" + str(i), "node": "fixture-node"},
                                "first": {"time": 1, "value": i},
                                "last": {"time": 2, "value": i},
                                "minimum": i,
                                "maximum": i,
                                "sample_count": 2,
                            }
                            for i in range(FIXTURE_SERIES_COUNT)
                        ],
                        "truncated_series": TRUNCATED_SERIES_COUNT,
                        "limitation": (
                            "No matching series or zero values do not establish service health."
                        ),
                    },
                }
            ],
            "artifact_context": {
                "index": [
                    {"id": "E001", "path": "metrics.json"},
                    {"id": "E002", "path": "logs.json"},
                ]
            },
            "missing": ["No trace collected."],
        },
    }


class CapturedCallModel(Protocol):
    """Duck-type of integrations.Model with an instrumented batch call."""

    call: Mock

    def payload(self, task: str, data: object, schema: object) -> dict[str, object]:
        """Build the bounded HTTP request body for one completion."""
        ...

    def budget_reservation(self, body: dict[str, object]) -> int:
        """Report the reviewed reservation, in tokens, for this request."""
        ...

    def analyze(self, event: object, match: object, evidence: object) -> object:
        """Run the model on the projected context."""
        ...


def query_result(data: dict[str, object]) -> dict[str, object]:
    """Return the single metric query's result dict from the fixture."""
    evidence = cast("dict[str, object]", data["evidence"])
    query = cast("list[dict[str, object]]", evidence["queries"])[0]
    return cast("dict[str, object]", query["result"])


def series_rows(data: dict[str, object]) -> list[dict[str, object]]:
    """Return the fixture's metric series rows."""
    return cast("list[dict[str, object]]", query_result(data)["series"])


class CapturedProjectionError(Exception):
    """Raised by the stubbed callable to stop after the first model call."""


class AnalysisContextProjectionTests(unittest.TestCase):
    """Tests for the pre-analysis metric-series projection."""

    def test_complete_snapshot_and_all_references_untouched(self) -> None:
        """Project a metric snapshot without rewriting originals or references."""
        data = context()
        original = copy.deepcopy(data)
        out = project_metric_series(data, 16)
        assert data == original
        assert out["preliminary_match"] == original["preliminary_match"]
        out_evidence = cast("dict[str, object]", out["evidence"])
        original_evidence = cast("dict[str, object]", original["evidence"])
        assert out_evidence["artifact_context"] == original_evidence["artifact_context"]
        assert out_evidence["missing"] == original_evidence["missing"]
        query = cast("dict[str, object]", cast("list[object]", out_evidence["queries"])[0])
        before = cast("dict[str, object]", cast("list[object]", original_evidence["queries"])[0])
        assert query["path"] == before["path"]
        assert query["parameters"] == before["parameters"]
        result = cast("dict[str, object]", query["result"])
        before_result = cast("dict[str, object]", before["result"])
        original_series = cast("list[object]", before_result["series"])
        assert result["series"] == original_series[:16]
        meta = cast("dict[str, object]", result["model_series_projection"])
        assert (
            meta["original_series_count"],
            meta["selected_series_count"],
            meta["omitted_series_count"],
        ) == (100, 16, 84)
        assert meta["original_series_sha256"] == digest(original_series)
        assert result["truncated_series"] == TRUNCATED_SERIES_COUNT
        assert "not reviewed" in cast("str", meta["limitation"])
        assert "not relevance ranking" in cast("str", meta["selection"])

    def test_unknown_result_and_source_not_projected(self) -> None:
        """Leave unknown result shapes and sources alone."""
        results: tuple[object, ...] = (
            [],
            None,
            {},
            {"format": "other", "series": list(range(100))},
        )
        for result in results:
            data = context()
            cast(
                "dict[str, object]",
                cast("list[object]", cast("dict[str, object]", data["evidence"])["queries"])[0],
            )["result"] = result
            assert project_metric_series(data, 1) is data
        data = context()
        cast(
            "dict[str, object]",
            cast("list[object]", cast("dict[str, object]", data["evidence"])["queries"])[0],
        )["source"] = "loki_logs"
        assert project_metric_series(data, 1) is data

    def test_no_bundle_and_small_query_no_change(self) -> None:
        """Keep bundleless and empty-series contexts, reject bogus limits."""
        data = context()
        evidence = cast("dict[str, object]", data["evidence"])
        del evidence["artifact_context"]
        assert project_metric_series(data, 1) is data
        data = context()
        query = cast(
            "dict[str, object]",
            cast("list[object]", cast("dict[str, object]", data["evidence"])["queries"])[0],
        )
        cast("dict[str, object]", query["result"])["series"] = []
        assert project_metric_series(data, 1) is data
        for raw_limit in [0, 17, True, 1.5]:
            limit = cast("int", raw_limit)
            with pytest.raises(ValueError, match="limit"):
                project_metric_series(context(), limit)

    def test_adaptive_projection_uses_complete_budget_and_calls_model_only_once(self) -> None:
        """One bounded call per analysis, originals never rewritten.

        Label fixtures are small scalar fields/cardinality,
        not one huge excerptable string.
        """
        data = context()
        http = Mock()
        model = cast("CapturedCallModel", Model(http, "unused"))
        captured: list[object] = []
        for row in series_rows(data):
            cast("dict[str, object]", row["labels"]).update(
                {f"label_{i}": "fixture-value-" + str(i) * 4 for i in range(15)}
            )
        evidence = cast("dict[str, object]", copy.deepcopy(data["evidence"]))
        artifact = evidence.pop("artifact_context")
        evidence["bundle"] = {"model_context": artifact}
        original = copy.deepcopy((data["alert"], data["preliminary_match"], evidence))

        def call(_task: str, projected: object, schema: object, _deadline: float) -> object:
            """Record the projected context, check the budget, and stop the run."""
            captured.append(projected)
            projection = cast("dict[str, object]", projected)
            queries = cast(
                "list[dict[str, object]]",
                cast("dict[str, object]", projection["evidence"])["queries"],
            )
            query_result = cast("dict[str, object]", queries[0]["result"])
            compaction = cast("dict[str, object]", query_result["compaction"])
            assert (
                model.budget_reservation(model.payload("analyze", projected, schema))
                <= METADATA_BUDGET_CAP
            )
            assert compaction["omitted_series_count"] == 0
            assert len(cast("list[object]", query_result["series"])) == FIXTURE_SERIES_COUNT
            raise CapturedProjectionError

        model.call = Mock(side_effect=call)
        with pytest.raises(CapturedProjectionError):
            model.analyze(data["alert"], data["preliminary_match"], evidence)
        assert len(captured) == 1
        assert original == (data["alert"], data["preliminary_match"], evidence)
        http.request.assert_not_called()

    def test_irreducible_protected_metadata_stays_fatal_without_paid_request(self) -> None:
        """Fail before the first paid request when metadata cannot be reduced."""
        data = context()
        cast("dict[str, object]", data["alert"])["path"] = ["x" * 120000] * 5
        evidence = cast("dict[str, object]", data["evidence"])
        artifact = evidence.pop("artifact_context")
        evidence["bundle"] = {"model_context": artifact}
        http = Mock()
        model = Model(http, "unused")
        with pytest.raises(Failure) as caught:
            model.analyze(data["alert"], data["preliminary_match"], evidence)
        assert caught.value.code == "LLM_CONTEXT_METADATA_TOO_LARGE"
        http.request.assert_not_called()


class CompactionPipelineTests(unittest.TestCase):
    """Tests for the dictionary compaction pipeline and its decodings."""

    def test_roundtrip_every_row_label_time_extremum_and_null(self) -> None:
        """Compact to a table and decode back to the exact original rows."""
        data = context()
        rows = series_rows(data)
        cast("dict[str, object]", rows[0]["labels"])["optional"] = ""
        cast("dict[str, object]", rows[1]["labels"])["another"] = "value"
        for i, row in enumerate(rows):
            cast("dict[str, object]", row["labels"])["pool"] = (
                "pool-a-" if i % 2 else "pool-b-"
            ) * 12
        rows[2]["first"] = None
        before = copy.deepcopy(data)
        out = compact_analysis_context(data, dictionary=True)
        q = cast(
            "dict[str, object]",
            cast("list[object]", cast("dict[str, object]", out["evidence"])["queries"])[0],
        )
        table = cast("dict[str, object]", q["result"])
        decoded: list[dict[str, object]] = []
        assert "label_values" in table
        for values in cast("list[list[object]]", table["series"]):
            row = dict(zip(cast("list[str]", table["columns"]), values, strict=True))
            label_ids = cast("list[object]", row["labels"])
            row["labels"] = {
                **cast("dict[str, str]", table["common_labels"]),
                **{
                    k: (
                        cast("dict[str, str]", table["label_values"])[cast("str", v)]
                        if "label_values" in table
                        else v
                    )
                    for k, v in zip(
                        cast("list[str]", table["label_columns"]), label_ids, strict=True
                    )
                    if v is not None
                },
            }
            for k, t in cast("dict[str, int]", table["shared_times"]).items():
                row[k] = {"time": t, "value": row[k]}
            decoded.append(row)
        assert decoded == rows
        assert data == before
        assert cast("dict[str, object]", table["compaction"])["source_summary_sha256"] == digest(
            rows
        )
        assert table["truncated_series"] == TRUNCATED_SERIES_COUNT
        before_evidence = cast("dict[str, object]", before["evidence"])
        out_evidence = cast("dict[str, object]", out["evidence"])
        assert out_evidence["artifact_context"] == before_evidence["artifact_context"]
        before_q = cast("dict[str, object]", cast("list[object]", before_evidence["queries"])[0])
        assert q["path"] == before_q["path"]
        assert q["parameters"] == before_q["parameters"]

    def test_unknown_row_field_or_source_is_not_silently_dropped(self) -> None:
        """Keep unknown row fields and sources instead of dropping them."""
        data = context()
        series_rows(data)[0]["unknown"] = "important"
        assert compact_analysis_context(data) == data
        data = context()
        evidence = cast("dict[str, object]", data["evidence"])
        cast("list[dict[str, object]]", evidence["queries"])[0]["source"] = "loki_logs"
        assert compact_analysis_context(data) == data

    def test_peak_on_last_series_survives_no_prefix_or_health_claim(self) -> None:
        """Keep a late peak series unchanged and free of health claims."""
        data = context()
        rows = series_rows(data)
        rows[-1]["maximum"] = PEAK_SERIES_MAXIMUM
        compacted = compact_analysis_context(data)
        compacted_query = cast(
            "dict[str, object]",
            cast("list[object]", cast("dict[str, object]", compacted["evidence"])["queries"])[0],
        )
        result = cast("dict[str, object]", compacted_query["result"])
        series = cast("list[list[object]]", result["series"])
        columns = cast("list[str]", result["columns"])
        assert series[-1][columns.index("maximum")] == PEAK_SERIES_MAXIMUM
        assert cast("dict[str, object]", result["compaction"])["omitted_series_count"] == 0
        assert "do not establish health" in cast(
            "str", cast("dict[str, object]", result["compaction"])["limitation"]
        )

    def test_sensitive_label_keys_keep_keyed_structure_for_payload_redaction(self) -> None:
        """Keep sensitive label keys intact so payload redaction can see them."""
        data = context()
        rows = series_rows(data)
        sensitive_key = "password"
        for row in rows:
            cast("dict[str, object]", row["labels"])[sensitive_key] = "not-a-real-secret-fixture"
        out = compact_analysis_context(data)
        assert out == data
        body = Model(Mock(), "unused").payload("fixture", out, REPORT_SCHEMA)
        assert "not-a-real-secret-fixture" not in json.dumps(body)

    def test_long_table_identity_is_not_silently_excerpted(self) -> None:
        """Long stable table identities stay whole under bounded contexts."""
        data = context()
        rows = series_rows(data)
        for row in rows:
            cast("dict[str, object]", row["labels"])["id"] = "stable-" + ("x" * 900)
        compacted = compact_analysis_context(data)
        compacted_evidence = cast("dict[str, object]", compacted["evidence"])
        compacted_query = cast(
            "dict[str, object]", cast("list[object]", compacted_evidence["queries"])[0]
        )
        bounded = cast("dict[str, object]", Model.bounded_context(compacted, CONTEXT_BOUND_LIMIT))
        bounded_evidence = cast("dict[str, object]", bounded["evidence"])
        bounded_query = cast(
            "dict[str, object]", cast("list[object]", bounded_evidence["queries"])[0]
        )
        assert cast("dict[str, object]", bounded_query["result"]) == cast(
            "dict[str, object]", compacted_query["result"]
        )


if __name__ == "__main__":
    unittest.main()
