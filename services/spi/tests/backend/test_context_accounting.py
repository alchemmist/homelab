"""Validated byte-bound contract; fixtures contain no production evidence.

Byte-bound ledger budgets are exercised by these accounting
tests.
"""

import copy
import os
import unittest
from typing import Protocol, cast
from unittest.mock import Mock

import pytest
import test_triage as f
from core import MATCH_SCHEMA, Failure
from integrations import Model, _TokenCounter

MINUTE_TOKEN_LIMIT = 30000
ROUTE_PATHOLOGICAL_CHARS = 120000
LONG_REPORT_DEPTH = 120


class InstrumentedModel(Protocol):
    """Duck-type of integrations.Model with an instrumented batch call."""

    call: Mock
    counter: _TokenCounter | None

    def payload(self, task: str, data: object, schema: object) -> dict[str, object]:
        """Build the bounded HTTP request body for one completion."""
        ...

    def reservation(self, body: dict[str, object]) -> int:
        """Report the reviewed reservation, in tokens, for this request."""
        ...

    def budget_reservation(self, body: dict[str, object]) -> int:
        """Report the reviewed reservation, in tokens, for this request."""
        ...

    def match(self, event: object, issues: object, **kw: object) -> object:
        """Run the bounded match pass."""
        ...

    def analyze(self, event: object, match: object, evidence: object) -> object:
        """Run the bounded analyze pass."""
        ...


class StopError(Exception):
    """Raised by the stubbed call to inspect one bounded analyze payload."""


class StopLocalError(Exception):
    """Raised by the stubbed call to inspect one local-mode analyze payload."""


class ContextAccountingTests(unittest.TestCase):
    """Byte-bound accounting contracts over payloads, excerpts and analyses."""

    def test_contract_and_schema_completion(self) -> None:
        """The base contract schema is complete exactly as shipped."""
        h = Mock()
        m = Model(h, "unused")
        b = m.payload("x", {"text": 'é😀"\\\n' * 100}, MATCH_SCHEMA)
        n = m.reservation(b)
        b["max_tokens"] = cast("int", b["max_tokens"]) + 123
        assert m.reservation(b) == n + 123
        cast("dict[str, object]", b["response_format"])["extra"] = "x" * 123
        assert m.reservation(b) > n + 246
        changes: tuple[dict[str, object], ...] = (
            {"model": "other"},
            {"tools": []},
            {"chat_template_kwargs": {"enable_thinking": True}},
            {"messages": []},
        )
        for change in changes:
            with pytest.raises(Failure) as e:
                m.reservation({**b, **change})
            assert e.value.code == "LLM_ACCOUNTING_CONTRACT_MISMATCH"
        h.request.assert_not_called()

    def test_excerpts_identity_reference_metadata_and_no_mutation(self) -> None:
        """Excerpt identity, references and metadata survive without mutation."""
        x: dict[str, object] = {
            "candidates": [{"number": n, "body": "😀" * 8000} for n in range(120)],
            "index": [{"id": "E001", "path": "original/reference", "excerpt": "x" * 40000}],
            "missing": [{"reason": "not collected"}],
            "truncated": True,
        }
        old = copy.deepcopy(x)
        v = cast("dict[str, object]", Model.bounded_context(x))
        assert x == old
        candidates = cast("list[dict[str, object]]", v["candidates"])
        assert [c["number"] for c in candidates] == list(range(120))
        index = cast("list[dict[str, object]]", v["index"])
        assert index[0]["id"] == "E001"
        assert index[0]["path"] == "original/reference"
        assert v["missing"] == x["missing"]
        assert v["truncated"]
        for c in candidates:
            body = cast("dict[str, object]", c["body"])
            assert body["truncated"]
            assert cast("int", body["unreviewed_bytes"]) > 0

    def test_matching_event_bounded_and_all_identities(self) -> None:
        """Event matching stays bounded while every identity is reviewed."""
        m = cast("InstrumentedModel", Model(Mock(), "unused"))
        event = f.event()
        event["description"] = "x" * 1000000
        seen: list[object] = []

        def call(task: str, data: object, schema: object, _deadline: float) -> dict[str, object]:
            """Accept any bounded batch and record every reviewed number."""
            record = cast("dict[str, object]", data)
            assert m.reservation(m.payload(task, record, schema)) <= MINUTE_TOKEN_LIMIT
            alert = cast("dict[str, object]", record["alert"])
            description = cast("dict[str, object]", alert["description"])
            assert description["truncated"]
            batch = cast("list[dict[str, object]]", record["open_issues"])
            seen.extend(x["number"] for x in batch)
            return {
                "issue_number": 0,
                "reason": "No same problem.",
                "confidence": "low",
            }

        m.call = Mock(side_effect=call)
        m.match(event, [{"number": i, "body": "x" * 6000} for i in range(120)])
        assert seen == list(range(120))

    def test_large_analysis_preserves_candidates_and_artifact_index(self) -> None:
        """Large analyses preserve candidates and the artifact index."""
        m = cast("InstrumentedModel", Model(Mock(), "unused"))
        event = f.event()
        event["description"] = "x" * 80000
        match: dict[str, object] = {
            "candidates": [{"number": n, "body": "report " * 5000} for n in range(3)],
            "reviewed_numbers": list(range(LONG_REPORT_DEPTH)),
        }
        evidence: dict[str, object] = {
            "bundle": {
                "model_context": {
                    "index": [{"id": "E001", "path": "artifact/reference"}],
                    "excerpt": "evidence " * 5000,
                }
            },
            "missing": ["logs not collected"],
        }
        original = copy.deepcopy((event, match, evidence))
        captured: dict[str, object] = {}

        def call(task: str, data: object, schema: object, _deadline: float) -> dict[str, object]:
            """Capture the bounded analyze payload and stop the run."""
            captured.update(cast("dict[str, object]", data))
            assert m.budget_reservation(m.payload(task, data, schema)) <= MINUTE_TOKEN_LIMIT
            raise StopError

        m.call = Mock(side_effect=call)
        with pytest.raises(StopError):
            m.analyze(event, match, evidence)
        assert (event, match, evidence) == original
        preliminary = cast("dict[str, object]", captured["preliminary_match"])
        assert [
            x["number"] for x in cast("list[dict[str, object]]", preliminary["candidates"])
        ] == [
            0,
            1,
            2,
        ]
        assert preliminary["reviewed_numbers"] == list(range(LONG_REPORT_DEPTH))
        evidence_view = cast("dict[str, object]", captured["evidence"])
        artifact = cast("dict[str, object]", evidence_view["artifact_context"])
        assert cast("list[dict[str, object]]", artifact["index"])[0]["id"] == "E001"
        alert = cast("dict[str, object]", captured["alert"])
        assert cast("dict[str, object]", alert["description"])["truncated"]

    def test_irreducible_metadata_visible_without_transport(self) -> None:
        """Irreducible metadata fails visibly before any transport call."""
        h = Mock()
        m = Model(h, "unused")
        event = f.event()
        event["path"] = ["x" * ROUTE_PATHOLOGICAL_CHARS] * 5
        with pytest.raises(Failure) as e:
            m.analyze(event, {"candidates": []}, {})
        assert e.value.code == "LLM_CONTEXT_METADATA_TOO_LARGE"
        h.request.assert_not_called()

    def test_local_120_long_report_analysis(self) -> None:
        """A local 120-long report analysis stays within one minute budget."""
        if os.environ.get("SPI_TOKEN_ACCOUNTING_MODE") != "local-qwen-v1":
            return
        m = cast("InstrumentedModel", Model(Mock(), "unused"))
        match: dict[str, object] = {
            "candidates": [{"number": n, "body": "report " * 5000} for n in range(120)],
            "reviewed_numbers": list(range(LONG_REPORT_DEPTH)),
        }
        evidence: dict[str, object] = {
            "bundle": {
                "model_context": {
                    "index": [{"id": "E001", "path": "artifact/reference"}],
                    "excerpt": "evidence " * 5000,
                }
            }
        }
        original = copy.deepcopy((match, evidence))
        captured: dict[str, object] = {}

        def call(task: str, data: object, schema: object, _deadline: float) -> dict[str, object]:
            """Capture the local-mode payload and stop the run."""
            captured.update(cast("dict[str, object]", data))
            assert (
                cast("_TokenCounter", m.counter).reservation(m.payload(task, data, schema))
                <= MINUTE_TOKEN_LIMIT
            )
            raise StopLocalError

        m.call = Mock(side_effect=call)
        with pytest.raises(StopLocalError):
            m.analyze(f.event(), match, evidence)
        assert (match, evidence) == original
        preliminary = cast("dict[str, object]", captured["preliminary_match"])
        assert [
            c["number"] for c in cast("list[dict[str, object]]", preliminary["candidates"])
        ] == list(range(LONG_REPORT_DEPTH))
        evidence_view = cast("dict[str, object]", captured["evidence"])
        artifact = cast("dict[str, object]", evidence_view["artifact_context"])
        assert cast("list[dict[str, object]]", artifact["index"])[0]["id"] == "E001"
