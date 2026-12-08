"""Catalog-size regressions: mock HTTP/model, no production inference.

Catalog-size and per-request bounds are pinned by these
regressions; in the admission-resume fixture the third batch
defers on purpose.
"""

import copy
import time
import unittest
from typing import Protocol, cast
from unittest.mock import Mock

import pytest
import test_triage as f
from core import Failure, digest
from integrations import GitHub, Model

GOOD: dict[str, object] = {
    "issue_number": 0,
    "reason": "No shared cause established.",
    "confidence": "low",
}

FINGERPRINTED_ISSUES = 121
REVIEWED_ISSUES = 241
BATCH_SIZE_LIMIT = 12
RESERVATION_LIMIT = 30000
DEADLINE_WINDOW_SECONDS = 1800
DEFERRED_BATCH = 3
RECEIPT_VERSION = 3
REVIEWED_BATCHES = 2


class InstrumentedModel(Protocol):
    """Duck-type of integrations.Model with HTTP and batch-call mocks."""

    http: Mock
    call: Mock

    def issues(self) -> list[dict[str, object]]:
        """Return the bounded open-issue snapshot."""
        ...

    pages: Mock

    def open_signature(self) -> str:
        """Return the digest of the current open-issue snapshot."""
        ...

    def payload(self, task: str, data: object, schema: object) -> dict[str, object]:
        """Build the bounded HTTP request body for one completion."""
        ...

    def budget_reservation(self, body: dict[str, object]) -> int:
        """Report the reviewed reservation, in tokens, for this request."""
        ...

    def match(
        self, event: object, issues: object, progress: object = None, **kw: object
    ) -> dict[str, object]:
        """Run the bounded match pass."""
        ...


class LargeCatalogTests(unittest.TestCase):
    """Tests for dispatcher behaviour on large SPI catalogs."""

    @staticmethod
    def issues(n: int) -> list[dict[str, object]]:
        """Build n synthetic open issues, and page them as one fixture page.

        The paging method is monkeypatched at runtime with a
        single fixture page.
        """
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
        """121 open issues are fingerprinted without any model review."""
        http = Mock()
        g = cast("InstrumentedModel", GitHub(http, "unused"))
        rows = self.issues(FINGERPRINTED_ISSUES)
        g.pages = Mock(side_effect=lambda _path: iter(copy.deepcopy(rows)))
        actual = g.issues()
        assert len(actual) == FINGERPRINTED_ISSUES
        assert g.open_signature() == digest([(x["number"], x["updated_at"]) for x in rows])
        http.request.assert_not_called()

    def test_all_241_issues_reviewed_with_unchanged_per_request_bounds(self) -> None:
        """All 241 issues review with unchanged per-request bounds."""
        http = Mock()
        m = cast("InstrumentedModel", Model(http, "test-only", store=Mock()))
        seen: list[object] = []

        def call(task: str, data: object, schema: object, deadline: float) -> dict[str, object]:
            """Accept any bounded request and record the reviewed issue numbers."""
            batch = cast("list[dict[str, object]]", cast("dict[str, object]", data)["open_issues"])
            assert len(batch) <= BATCH_SIZE_LIMIT
            assert m.budget_reservation(m.payload(task, data, schema)) <= RESERVATION_LIMIT
            assert deadline - time.monotonic() <= DEADLINE_WINDOW_SECONDS
            seen.extend(x["number"] for x in batch)
            return dict(GOOD)

        m.call = Mock(side_effect=call)
        result = m.match(f.event(), self.issues(REVIEWED_ISSUES))
        assert seen == list(range(1, REVIEWED_ISSUES + 1))
        assert result["reviewed_numbers"] == seen
        assert result["candidates"] == []
        http.request.assert_not_called()

    def test_admission_resume_reuses_existing_v3_paid_batch_receipts(self) -> None:
        """Admission resumes reuse already-paid v3 batch receipts."""
        http = Mock()
        m = cast("InstrumentedModel", Model(http, "test-only", store=Mock()))
        rows = self.issues(FINGERPRINTED_ISSUES)
        saved: list[object] = []
        calls: list[list[object]] = []

        def first(_task: str, data: object, _schema: object, _deadline: float) -> dict[str, object]:
            """Record one paid batch, then defer exactly on the third."""
            batch = cast("list[dict[str, object]]", cast("dict[str, object]", data)["open_issues"])
            calls.append([x["number"] for x in batch])
            if len(calls) == DEFERRED_BATCH:
                msg = "LLM_ADMISSION_DEFERRED"
                raise Failure(msg, 61)
            return dict(GOOD)

        m.call = Mock(side_effect=first)
        with pytest.raises(Failure, match="LLM_ADMISSION_DEFERRED"):
            m.match(f.event(), rows, on_progress=lambda p: saved.append(copy.deepcopy(p)))
        last = cast("dict[str, object]", saved[-1])
        assert last["version"] == RECEIPT_VERSION
        assert len(cast("list[object]", last["reviews"])) == REVIEWED_BATCHES
        completed = [x for batch in calls[:REVIEWED_BATCHES] for x in batch]
        resumed: list[object] = []

        def second(
            _task: str, data: object, _schema: object, _deadline: float
        ) -> dict[str, object]:
            """Replay the resumed batches and record their issue numbers."""
            batch = cast("list[dict[str, object]]", cast("dict[str, object]", data)["open_issues"])
            resumed.extend(x["number"] for x in batch)
            return dict(GOOD)

        m.call = Mock(side_effect=second)
        result = m.match(f.event(), rows, progress=saved[-1])
        assert result["reviewed_numbers"] == list(range(1, FINGERPRINTED_ISSUES + 1))
        assert not set(completed) & set(resumed)
        assert completed + resumed == list(range(1, FINGERPRINTED_ISSUES + 1))


if __name__ == "__main__":
    unittest.main()
