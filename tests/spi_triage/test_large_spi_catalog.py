"""Catalog-size regressions: mock HTTP/model, no production inference."""

import copy
import time
import unittest
from unittest.mock import Mock

import pytest
import test_triage as f
from core import Failure, digest
from integrations import GitHub, Model

GOOD = {
    "issue_number": 0,
    "reason": "No shared cause established.",
    "confidence": "low",
}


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


class LargeCatalogTests(unittest.TestCase):
    """Tests for dispatcher behaviour on large SPI catalogs."""

    @staticmethod
    def issues(n: int) -> list[dict[str, object]]:
        """Build n synthetic open issues."""
        return [
            {
                "number": i + 1,
                "title": "[SPI] fixture",
                "body": "bounded fixture",
                "updated_at": "2026-11-08T00:00:00Z",
            }
            for i in range(n)
        ]

    def test_121_open_issues_can_be_fingerprinted_without_model_review(self) -> None:
        """Verify 121 open issues are fingerprinted without model review."""
        http = Mock()
        g = GitHub(http, "unused")
        fingerprinted_issues = 121
        rows = self.issues(fingerprinted_issues)
        pages_method = "pages"
        setattr(g, pages_method, Mock(side_effect=lambda _path: iter(copy.deepcopy(rows))))
        actual = g.issues()
        assert len(actual) == fingerprinted_issues
        assert g.open_signature() == digest([(x["number"], x["updated_at"]) for x in rows])
        http.request.assert_not_called()

    def test_all_241_issues_reviewed_with_unchanged_per_request_bounds(self) -> None:
        """Verify all 241 issues review with unchanged request bounds."""
        http = Mock()
        m = Model(http, "test-only", store=Mock())
        seen: list[object] = []

        def call(
            task: str, data: dict[str, object], schema: dict[str, object], deadline: float
        ) -> dict[str, object]:
            batch = view(data)["open_issues"]
            # Match batches are capped: at most 12 issues, 30k reserved tokens, 30 min.
            batch_size_limit = 12
            reservation_limit = 30000
            deadline_window_seconds = 1800
            issue_rows = entries(batch)
            assert len(issue_rows) <= batch_size_limit
            assert m.budget_reservation(m.payload(task, data, schema)) <= reservation_limit
            assert deadline - time.monotonic() <= deadline_window_seconds
            seen.extend(view(x)["number"] for x in issue_rows)
            return dict(GOOD)

        call_method = "call"
        setattr(m, call_method, call)
        result = m.match(f.event(), self.issues(241))
        assert seen == list(range(1, 242))
        assert result["reviewed_numbers"] == seen
        assert result["candidates"] == []
        http.request.assert_not_called()

    def test_admission_resume_reuses_existing_v3_paid_batch_receipts(self) -> None:
        """Verify admission resumes reuse existing paid batch receipts."""
        m = Model(Mock(), "test-only", store=Mock())
        rows = self.issues(121)
        saved: list[object] = []
        calls: list[list[object]] = []
        # The third batch defers admission; the resumed receipt keeps version 3
        # with two reviewed batches.
        deferred_batch = 3
        receipt_version = 3
        reviewed_batches = 2

        def first(
            _task: str, data: dict[str, object], _schema: dict[str, object], _deadline: float
        ) -> dict[str, object]:
            calls.append([view(x)["number"] for x in entries(view(data)["open_issues"])])
            if len(calls) == deferred_batch:
                msg = "LLM_ADMISSION_DEFERRED"
                raise Failure(msg, 61)
            return dict(GOOD)

        first_method = "call"
        setattr(m, first_method, first)
        with pytest.raises(Failure, match="LLM_ADMISSION_DEFERRED"):
            m.match(f.event(), rows, on_progress=lambda p: saved.append(copy.deepcopy(p)))
        receipt = view(saved[-1])
        assert receipt["version"] == receipt_version
        assert len(entries(receipt["reviews"])) == reviewed_batches
        completed = [x for batch in calls[:2] for x in batch]
        resumed: list[object] = []

        def second(
            _task: str, data: dict[str, object], _schema: dict[str, object], _deadline: float
        ) -> dict[str, object]:
            resumed.extend(view(x)["number"] for x in entries(view(data)["open_issues"]))
            return dict(GOOD)

        second_method = "call"
        setattr(m, second_method, second)
        result = m.match(f.event(), rows, progress=saved[-1])
        assert result["reviewed_numbers"] == list(range(1, 122))
        assert not set(completed) & set(resumed)
        assert completed + resumed == list(range(1, 122))


if __name__ == "__main__":
    unittest.main()
