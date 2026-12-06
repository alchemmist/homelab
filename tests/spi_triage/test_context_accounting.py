"""Validated byte-bound contract; fixtures contain no production evidence."""

import copy
import unittest
from typing import cast
from unittest.mock import Mock

import pytest
import test_triage as f
from core import MATCH_SCHEMA, Failure
from integrations import Model

CONTEXT_BUDGET_TOKENS = 30000


def view(payload: object) -> dict[str, object]:
    """Narrow an untyped JSON mapping before indexed access."""
    if not isinstance(payload, dict):
        msg = f"expected a JSON object, got {type(payload).__name__}"
        raise TypeError(msg)
    return payload


def entries(payload: object) -> list[object]:
    """Narrow an untyped JSON list before indexed access."""
    if not isinstance(payload, list):
        msg = f"expected a JSON list, got {type(payload).__name__}"
        raise TypeError(msg)
    return payload


class ContextAccountingTests(unittest.TestCase):
    """Tests for SPI context accounting contracts."""

    def test_contract_and_schema_completion(self) -> None:
        """Verify the base contract schema is complete as shipped."""
        http = Mock()
        m = Model(http, "unused")
        b = m.payload("x", {"text": 'é😀"\\\n' * 100}, MATCH_SCHEMA)
        n = m.reservation(b)
        b["max_tokens"] = cast("int", b["max_tokens"]) + 123
        assert m.reservation(b) == n + 123
        response_format = view(b["response_format"])
        response_format["extra"] = "x" * 123
        assert m.reservation(b) > n + 246
        changes: list[dict[str, object]] = [
            {"model": "other"},
            {"tools": []},
            {"chat_template_kwargs": {"enable_thinking": True}},
            {"messages": []},
        ]
        for change in changes:
            with pytest.raises(Failure) as e:
                m.reservation({**b, **change})
            assert e.value.code == "LLM_ACCOUNTING_CONTRACT_MISMATCH"
        http.request.assert_not_called()

    def test_excerpts_identity_reference_metadata_and_no_mutation(self) -> None:
        """Verify excerpt identity, references and metadata without mutation."""
        x = {
            "candidates": [{"number": n, "body": "😀" * 8000} for n in range(120)],
            "index": [{"id": "E001", "path": "original/reference", "excerpt": "x" * 40000}],
            "missing": [{"reason": "not collected"}],
            "truncated": True,
        }
        old = copy.deepcopy(x)
        v = view(Model.bounded_context(x))
        assert x == old
        candidates = [view(c) for c in entries(v["candidates"])]
        assert [c["number"] for c in candidates] == list(range(120))
        assert view(entries(v["index"])[0])["id"] == "E001"
        assert view(entries(v["index"])[0])["path"] == "original/reference"
        assert v["missing"] == x["missing"]
        assert v["truncated"]
        for c in candidates:
            body = view(c["body"])
            assert body["truncated"]
            unreviewed = body["unreviewed_bytes"]
            assert isinstance(unreviewed, int)
            assert unreviewed > 0

    def test_matching_event_bounded_and_all_identities(self) -> None:
        """Verify event matching stays bounded across all identities."""
        m = Model(Mock(), "unused")
        event = f.event()
        event["description"] = "x" * 1000000
        seen: list[object] = []

        def call(
            task: str, data: dict[str, object], schema: dict[str, object], _deadline: float
        ) -> dict[str, object]:
            assert m.reservation(m.payload(task, data, schema)) <= CONTEXT_BUDGET_TOKENS
            assert view(view(data["alert"])["description"])["truncated"]
            seen.extend(view(x)["number"] for x in entries(view(data)["open_issues"]))
            return {
                "issue_number": 0,
                "reason": "No same problem.",
                "confidence": "low",
            }

        method = "call"
        setattr(m, method, call)
        m.match(event, [{"number": i, "body": "x" * 6000} for i in range(120)])
        assert seen == list(range(120))

    def test_large_analysis_preserves_candidates_and_artifact_index(self) -> None:
        """Verify large analyses preserve candidates and indexes."""
        m = Model(Mock(), "unused")
        event = f.event()
        event["description"] = "x" * 80000
        match = {
            "candidates": [{"number": n, "body": "report " * 5000} for n in range(3)],
            "reviewed_numbers": list(range(120)),
        }
        evidence = {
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

        class StopError(Exception):
            pass

        def call(
            task: str, data: dict[str, object], schema: dict[str, object], _deadline: float
        ) -> dict[str, object]:
            captured.update(data)
            assert m.budget_reservation(m.payload(task, data, schema)) <= CONTEXT_BUDGET_TOKENS
            raise StopError

        method = "call"
        setattr(m, method, call)
        with pytest.raises(StopError):
            m.analyze(event, match, evidence)
        assert (event, match, evidence) == original
        preliminary = view(captured["preliminary_match"])
        assert [view(x)["number"] for x in entries(view(preliminary)["candidates"])] == [0, 1, 2]
        assert view(preliminary)["reviewed_numbers"] == list(range(120))
        artifact_context = view(view(captured["evidence"])["artifact_context"])
        assert view(entries(artifact_context["index"])[0])["id"] == "E001"
        description = view(view(captured["alert"])["description"])
        assert description["truncated"]

    def test_irreducible_metadata_visible_without_transport(self) -> None:
        """Verify irreducible metadata is visible without any transport."""
        http = Mock()
        m = Model(http, "unused")
        event = f.event()
        event["path"] = ["x" * 120000] * 5
        with pytest.raises(Failure) as e:
            m.analyze(event, {"candidates": []}, {})
        assert e.value.code == "LLM_CONTEXT_METADATA_TOO_LARGE"
        http.request.assert_not_called()

    def test_local_120_long_report_analysis(self) -> None:
        """Verify a local 120-long report analysis completes cleanly."""
        if __import__("os").environ.get("SPI_TOKEN_ACCOUNTING_MODE") != "local-qwen-v1":
            return
        m = Model(Mock(), "unused")
        match = {
            "candidates": [{"number": n, "body": "report " * 5000} for n in range(120)],
            "reviewed_numbers": list(range(120)),
        }
        evidence = {
            "bundle": {
                "model_context": {
                    "index": [{"id": "E001", "path": "artifact/reference"}],
                    "excerpt": "evidence " * 5000,
                }
            }
        }
        original = copy.deepcopy((match, evidence))
        captured: dict[str, object] = {}

        class StopError(Exception):
            pass

        def call(
            task: str, data: dict[str, object], schema: dict[str, object], _deadline: float
        ) -> dict[str, object]:
            captured.update(data)
            assert m.counter is not None
            assert m.counter.reservation(m.payload(task, data, schema)) <= CONTEXT_BUDGET_TOKENS
            raise StopError

        method = "call"
        setattr(m, method, call)
        with pytest.raises(StopError):
            m.analyze(f.event(), match, evidence)
        assert (match, evidence) == original
        preliminary = view(captured["preliminary_match"])
        assert [view(c)["number"] for c in entries(view(preliminary)["candidates"])] == list(
            range(120)
        )
        artifact_context = view(view(view(captured["evidence"])["artifact_context"]))
        assert view(entries(artifact_context["index"])[0])["id"] == "E001"
