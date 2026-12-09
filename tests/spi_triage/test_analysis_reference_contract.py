"""Reference prevention/validation tests; mock HTTP only, no provider calls."""

import copy
import json
import re
import time
import unittest
from typing import cast
from unittest.mock import Mock, patch

import pytest
import test_triage as f
from core import REPORT_SCHEMA, Failure
from integrations import Model


def view(payload: object) -> dict[str, object]:
    """Narrow an untyped JSON mapping before indexed access."""
    if not isinstance(payload, dict):
        msg = f"expected a JSON object, got {type(payload).__name__}"
        raise TypeError(msg)
    return payload


@patch.dict("os.environ", {"SPI_TOKEN_ACCOUNTING_MODE": "byte-bound-v1"})
class ReferenceContractTests(unittest.TestCase):
    """Evidence-reference contracts for the mocked analysis model."""

    def model(self) -> Model:
        """Build a mocked analysis model with a mock store."""
        return Model(Mock(), "test-only", store=Mock())

    @staticmethod
    def data(
        ids: tuple[str, ...] = ("E002", "E007"),
    ) -> dict[str, dict[str, dict[str, list[dict[str, str]]]]]:
        """Return evidence context indexing the given ids."""
        return {"evidence": {"artifact_context": {"index": [{"id": x} for x in ids]}}}

    def test_guided_schema_requires_an_actual_id_without_mutating_global(self) -> None:
        """Require a real evidence id and leave the global schema unchanged."""
        m = self.model()
        before = copy.deepcopy(REPORT_SCHEMA)
        body = m.payload("analysis", self.data(), REPORT_SCHEMA)
        schema = view(view(view(body["response_format"])["json_schema"])["schema"])
        facts = view(view(view(schema)["properties"])["facts"])
        pattern = view(view(facts)["items"])["pattern"]
        assert isinstance(pattern, str)
        assert re.fullmatch(pattern, "A bounded observation [E002].") is not None
        assert re.fullmatch(pattern, "A\nmultiline observation [E007].") is not None
        for text in ("An uncited observation.", "Invented reference [E003]."):
            assert re.fullmatch(pattern, text) is None
        assert before == REPORT_SCHEMA
        reference_schema = view(view(REPORT_SCHEMA["properties"])["facts"])["items"]
        assert "pattern" not in view(reference_schema)
        assert m.budget_reservation(body) > 0
        http = cast("Mock", m.http)
        http.request.assert_not_called()

    def test_empty_index_requires_empty_verified_facts(self) -> None:
        """Force an empty fact list when the artifact index is empty."""
        m = self.model()
        body = m.payload("analysis", self.data(()), REPORT_SCHEMA)
        schema = view(view(view(body["response_format"])["json_schema"])["schema"])
        facts = view(view(schema["properties"])["facts"])
        assert facts["maxItems"] == 0
        result = f.report()
        result["facts"] = []
        http = cast("Mock", m.http)
        http.request.return_value = {"choices": [{"message": {"content": json.dumps(result)}}]}
        assert m.call("analysis", self.data(()), REPORT_SCHEMA, time.monotonic() + 20) == result

    def test_invalid_reference_fails_after_one_repair_and_logs_counts_not_content(
        self,
    ) -> None:
        """Log the invalid-reference count and omit the private fact text.

        Invalid evidence references trigger one retry, so the
        model is called twice.
        """
        m = self.model()
        result = f.report()
        result["facts"] = ["PRIVATE-FACT-TEXT [E002] and [E999]"]
        http = cast("Mock", m.http)
        http.request.return_value = {"choices": [{"message": {"content": json.dumps(result)}}]}
        with (
            self.assertLogs("integrations", level="WARNING") as logs,
            pytest.raises(Failure) as caught,
        ):
            m.call("analysis", self.data(), REPORT_SCHEMA, time.monotonic() + 20)
        assert caught.value.code == "LLM_INVALID_EVIDENCE_REFERENCE"
        expected_model_calls = 2
        assert cast("Mock", m.http.request).call_count == expected_model_calls
        text = "\n".join(logs.output)
        assert "unknown_reference_count" in text
        assert "PRIVATE-FACT-TEXT" not in text
        assert "E999" not in text

    def test_unsupported_artifact_identity_fails_before_any_paid_call(self) -> None:
        """Reject an illegal artifact id before HTTP or budget reservation."""
        m = self.model()
        with pytest.raises(Failure, match="LLM_INVALID_EVIDENCE_CONTEXT"):
            m.call(
                "analysis",
                self.data(("E001|.*",)),
                REPORT_SCHEMA,
                time.monotonic() + 20,
            )
        http = cast("Mock", m.http)
        http.request.assert_not_called()
        assert m.store is not None
        cast("Mock", m.store).reserve_llm.assert_not_called()

    def test_analysis_instructions_use_real_ids_not_a_fictional_example(self) -> None:
        """Put the real artifact ids, not a fictional example, in the task."""
        m = self.model()
        captured: dict[str, object] = {}

        def call(task: str, _data: object, _schema: object, _deadline: float) -> object:
            captured["task"] = task
            return f.report()

        method = "call"
        setattr(m, method, call)
        evidence = {"bundle": {"model_context": self.data()["evidence"]["artifact_context"]}}
        m.analyze(f.event(), {"candidates": []}, evidence)
        task = cast("str", captured["task"])
        assert "E002" in task
        assert "E007" in task
        assert "[E003]" not in task
        assert "facts=[]" in task


if __name__ == "__main__":
    unittest.main()
