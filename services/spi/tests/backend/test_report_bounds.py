"""Offline regression for #17941: bounded generation, never partial-report salvage.

Reviewed generation budgets: the guided analysis completion cap, the
match budget and the conservative worst-case byte bound of one
canonical report.
"""

import copy
import json
import time
import unittest
from collections.abc import Callable, Collection
from typing import TYPE_CHECKING, Protocol, cast
from unittest.mock import Mock, patch

import pytest
import test_triage as f

if TYPE_CHECKING:
    from services.spi.backend.core import MATCH_SCHEMA, REPORT_SCHEMA, Failure, validate
else:
    from core import MATCH_SCHEMA, REPORT_SCHEMA, Failure, validate
if TYPE_CHECKING:
    from services.spi.backend.integrations import Model
else:
    from integrations import Model
if TYPE_CHECKING:
    from services.spi.backend.report_bounds import (
        ARRAY_LIMITS,
        TEXT_LIMITS,
        guided_report_schema,
        validate_generated_report,
    )
else:
    from report_bounds import (
        ARRAY_LIMITS,
        TEXT_LIMITS,
        guided_report_schema,
        validate_generated_report,
    )
ANALYSIS_MAX_TOKENS = 2500
MATCH_MAX_TOKENS = 768
WORST_CASE_BYTE_CAP = 2200


def maximal(schema: object) -> dict[str, object]:
    """Build the worst-case report with every prose field at its reviewed maximum."""
    properties = cast(
        "dict[str, dict[str, object]]", cast("dict[str, object]", schema)["properties"]
    )
    out: dict[str, object] = {}
    for key, p in properties.items():
        if "enum" in p:
            out[key] = max(cast("list[object]", p["enum"]), key=lambda x: len(str(x)))
        elif p["type"] == "integer":
            out[key] = p["maximum"]
        elif p["type"] == "array":
            items = cast("dict[str, object]", p["items"])
            element = "!" * cast("int", items["maxLength"])
            out[key] = [element] * cast("int", p["maxItems"])
        else:
            out[key] = "!" * cast("int", p["maxLength"])
    return out


class CapturedCallModel(Protocol):
    """Duck-type of integrations.Model with an instrumented batch call."""

    call: Callable[[str, object, object, float], dict[str, object]]

    def analyze(self, event: object, match: object, evidence: object) -> object:
        """Run the analyzer; return its result payload."""
        ...


@patch.dict("os.environ", {"SPI_TOKEN_ACCOUNTING_MODE": "byte-bound-v1"})
class ReportBoundsTests(unittest.TestCase):
    """Tests for schema-bound generation without silent shortening."""

    http: Mock
    store: Mock

    def model(self) -> Model:
        """Build a model over fresh mocked HTTP and store adapters."""
        http, store = Mock(), Mock()
        self.http, self.store = http, store
        return Model(http, "test-only", store=store)

    def test_every_variable_prose_field_is_bounded_before_generation(self) -> None:
        """Every variable prose field carries its bound before generation.

        The upstream decoder ignores maxLength combined with pattern
        and crashes with multiple bounded pattern fields, so prose
        uses maxLength alone.
        """
        before = copy.deepcopy(REPORT_SCHEMA)
        m = self.model()
        body = m.payload("analysis", {}, REPORT_SCHEMA)
        response_format = cast("dict[str, object]", body["response_format"])
        json_schema = cast("dict[str, object]", response_format["json_schema"])
        schema = cast("dict[str, object]", json_schema["schema"])
        properties = cast("dict[str, dict[str, object]]", schema["properties"])
        for key, limit in TEXT_LIMITS.items():
            assert properties[key]["maxLength"] == limit
        for key, (count, length) in ARRAY_LIMITS.items():
            assert properties[key]["maxItems"] == count
            assert cast("dict[str, object]", properties[key]["items"])["maxLength"] == length
        assert body["max_tokens"] == ANALYSIS_MAX_TOKENS
        assert body["chat_template_kwargs"] == {"enable_thinking": False}
        assert "pattern" not in properties["summary"]
        fact_pattern = cast(
            "str", cast("dict[str, object]", properties["facts"]["items"])["pattern"]
        )
        assert "{1,120}" in fact_pattern
        assert before == REPORT_SCHEMA
        assert m.payload("match", {}, MATCH_SCHEMA)["max_tokens"] == MATCH_MAX_TOKENS
        self.http.request.assert_not_called()

    def test_worst_canonical_completion_fits_without_any_bpe_merges(self) -> None:
        """The worst canonical completion fits without any BPE merges.

        The byte-level upper bound is conservative: output BPE merges
        can only help.
        """
        schema = guided_report_schema(issue_numbers=[2147483647])
        value = maximal(schema)
        validate(value, schema)
        raw = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("ascii")
        assert len(raw) <= WORST_CASE_BYTE_CAP
        worst_tokens = cast("int", self.model().payload("x", {}, REPORT_SCHEMA)["max_tokens"])
        assert len(raw) < worst_tokens

    def test_fact_reference_and_prose_bounds_are_both_required(self) -> None:
        """Fact references and prose bounds are both required."""
        schema = guided_report_schema(["E007"])
        value = f.report()
        value["facts"] = ["Observation [E007]."]
        validate(value, schema)
        for fact in ("Observation [E999].", "Uncited observation.", "x" * 121 + " [E007]."):
            value["facts"] = [fact]
            with pytest.raises(Failure):
                validate(value, schema)
        value["facts"] = []
        validate(value, guided_report_schema([]))

    def test_fact_escaping_and_unbounded_list_loopholes_fail_validation(self) -> None:
        """Fact escaping and unbounded list loopholes fail validation."""
        schema = guided_report_schema()
        for text in ("line\nline", 'a"b', "a\\b", "a\tb", "a\u2028b"):
            value = f.report()
            value["facts"] = [text]
            with pytest.raises(Failure):
                validate(value, schema)
        for field, (maximum, _) in ARRAY_LIMITS.items():
            value = f.report()
            value[field] = ["safe"] * (maximum + 1)
            with pytest.raises(Failure):
                validate(value, schema)
        value = f.report()
        value["issue_number"] = 2147483648
        with pytest.raises(Failure):
            validate(value, schema)

    def test_upstream_ignoring_schema_is_not_published_or_regenerated(self) -> None:
        """An upstream ignoring the schema is neither published nor regenerated."""
        m = self.model()
        value = f.report()
        value["summary"] = "x" * 161

        def response() -> dict[str, object]:
            """Return one upstream response envelope around the bad report."""
            return {
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(value)}}]
            }

        self.http.request.return_value = response()
        with pytest.raises(Failure, match="LLM_INVALID_MODEL_SCHEMA"):
            m.call("analysis", {}, REPORT_SCHEMA, time.monotonic() + 30)
        assert self.http.request.call_count == 1
        self.store.finish_llm.assert_called_once()

    def test_length_finish_still_fails_even_when_content_parses(self) -> None:
        """A length finish still fails even when the content parses."""
        m = self.model()
        self.http.request.return_value = {
            "choices": [{"finish_reason": "length", "message": {"content": json.dumps(f.report())}}]
        }
        with pytest.raises(Failure, match="LLM_MODEL_OUTPUT_TRUNCATED"):
            m.call("analysis", {}, REPORT_SCHEMA, time.monotonic() + 30)
        assert self.http.request.call_count == 1
        self.store.finish_llm.assert_called_once()

    def test_history_is_not_reinterpreted_under_generation_limits(self) -> None:
        """History is never reinterpreted under the generation limits."""
        value = f.report()
        value["summary"] = "x" * 1000
        value["facts"] = ["Historical fact."] * 20
        validate(value, REPORT_SCHEMA)
        with pytest.raises(Failure):
            validate(value, guided_report_schema())

    def test_complete_short_report_uses_one_existing_paid_request(self) -> None:
        """One complete short report uses exactly one existing paid request."""
        m = self.model()
        value = f.report()
        self.http.request.return_value = {
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(value)}}]
        }
        assert m.call("analysis", {}, REPORT_SCHEMA, time.monotonic() + 30) == value
        assert self.http.request.call_count == 1
        self.store.reserve_llm.assert_called_once()

    def test_input_evidence_and_global_schema_are_not_shortened(self) -> None:
        """Input evidence and the global schema are not shortened."""
        m = self.model()
        data: dict[str, object] = {"evidence": {"logs": "private diagnostic " * 1000}}
        before = copy.deepcopy(data)
        body = m.payload("analysis", data, REPORT_SCHEMA)
        assert data == before
        messages = cast("list[dict[str, object]]", body["messages"])
        assert "private diagnostic " * 1000 in cast("str", messages[1]["content"])


@patch.dict("os.environ", {"SPI_TOKEN_ACCOUNTING_MODE": "byte-bound-v1"})
class ReportCompletenessTests(unittest.TestCase):
    """Tests for generated-report completeness verdicts."""

    def test_repeated_fragment_exhausts_one_shared_repair(self) -> None:
        """A repeated fragment exhausts the existing repair budget."""
        value = f.report()
        value["summary"] = "No application-level errors, pan"
        http, store = Mock(), Mock()
        m = Model(http, "test-only", store=store)
        http.request.return_value = {
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(value)}}]
        }
        with pytest.raises(Failure, match="LLM_INVALID_MODEL_SCHEMA"):
            m.call("analysis", {}, REPORT_SCHEMA, time.monotonic() + 30)
        assert http.request.call_count == 2
        assert store.finish_llm.call_count == 2

    def test_repair_accepts_complete_second_response(self) -> None:
        """One incomplete hypothesis may be regenerated once."""
        bad = f.report()
        bad["hypotheses"] = ["x" * 88]
        http = Mock()
        http.request.side_effect = [
            {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(value)}}]}
            for value in (bad, f.report())
        ]
        model = Model(http, "test-only", store=Mock())
        assert model.call("analysis", {}, REPORT_SCHEMA, time.monotonic() + 30) == f.report()
        assert http.request.call_count == 2

    def test_ellipsis_or_open_parenthetical_is_not_a_complete_generated_report(self) -> None:
        """An ellipsis or open parenthetical is not a completed report."""
        for text in ("The pod itself (", "Delivery failed...", "Delivery failed"):
            value = f.report()
            value["impact"] = text
            with pytest.raises(Failure):
                validate_generated_report(value, guided_report_schema())

    def test_prompt_contains_real_headroom_not_an_invisible_schema_reference(self) -> None:
        """Generated prompts contain real headroom, not invisible schema references."""
        m = cast("CapturedCallModel", Model(Mock(), "test-only", store=Mock()))
        captured: dict[str, object] = {}

        def call(task: str, _data: object, _schema: object, _deadline: float) -> dict[str, object]:
            """Record the analyzed task name and return one fixture report."""
            captured["task"] = task
            return f.report()

        m.call = call
        m.analyze(f.event(), {"candidates": []}, {})
        status = cast("str", captured.get("task", ""))
        assert "at most 8 words" in status
        assert "NOT a target to fill" in status
        assert "COMPLETE sentence" in status


@patch.dict("os.environ", {"SPI_TOKEN_ACCOUNTING_MODE": "byte-bound-v1"})
class TrailingCitationCompletenessTests(unittest.TestCase):
    """Tests for trailing citations and their allow-lists."""

    def test_complete_sentence_then_multiple_allowed_citations_is_unchanged(self) -> None:
        """A complete sentence with allowed citations stays unchanged."""
        for key in (
            "summary",
            "match_reason",
            "impact",
            "alert_assessment",
            "hypotheses",
            "service_actions",
            "monitoring_actions",
            "missing_evidence",
        ):
            for prose in (
                "Capacity is constrained. [E001]",
                "Inspect the disk! [E001][E002]",
                "Is usage stable? [E001] [E002]",
            ):
                value = f.report()
                value[key] = [prose] if isinstance(value[key], list) else prose
                before = copy.deepcopy(value)
                assert (
                    validate_generated_report(value, guided_report_schema(), ["E001", "E002"])
                    is value
                )
                assert value == before

    def test_citation_does_not_make_fragment_or_unknown_reference_complete(self) -> None:
        """Citations never make fragments or unknown references complete."""
        for prose in (
            "Capacity is [E001]",
            "Capacity is... [E001]",
            "Capacity is... [E001][E002]",
            "Capacity is constrained. [E999]",
            "Capacity is constrained. [E001] [E999]",
            "Capacity is constrained. [E001] arbitrary-tail",
            "Capacity is constrained. [garbage]",
            "[E001]",
        ):
            value = f.report()
            value["hypotheses"] = [prose]
            with pytest.raises(Failure):
                validate_generated_report(value, guided_report_schema(), ["E001", "E002"])

    def test_absent_or_empty_allowlist_does_not_authorize_citation_stripping(self) -> None:
        """Absent or empty allow-lists never authorize citation stripping."""
        allowlists: tuple[object, ...] = (None, [])
        for ids in allowlists:
            value = f.report()
            value["hypotheses"] = ["Capacity is constrained. [E001]"]
            with pytest.raises(Failure):
                validate_generated_report(
                    value, guided_report_schema(), cast("Collection[str]", ids)
                )

    def test_real_model_path_accepts_allowed_citations_in_one_call(self) -> None:
        """The real model path accepts allowed citations in one call."""
        http, store = Mock(), Mock()
        m = Model(http, "test-only", store=store)
        value = f.report()
        value["facts"] = ["Capacity is constrained [E001]."]
        value["hypotheses"] = ["Usage may rise. [E001]"]
        before = copy.deepcopy(value)
        data = {"evidence": {"artifact_context": {"index": [{"id": "E001"}]}}}
        http.request.return_value = {
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(value)}}]
        }
        assert (
            m.call("analysis", cast("object", data), REPORT_SCHEMA, time.monotonic() + 30) == before
        )
        assert http.request.call_count == 1
        store.reserve_llm.assert_called_once()

    def test_rejection_diagnostic_contains_only_fixed_field_reason_and_count(self) -> None:
        """Rejection diagnostics hold only fixed field reasons, never content."""
        value = f.report()
        value["impact"] = "private diagnostic fragment"
        with (
            self.assertLogs("report_bounds", level="WARNING") as logs,
            pytest.raises(Failure),
        ):
            validate_generated_report(value, guided_report_schema())
        assert "private diagnostic" not in str(logs.output)
        assert "INCOMPLETE_SENTENCE" in str(logs.output)
