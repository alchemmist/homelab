"""Reference prevention/validation tests; mock HTTP only, no provider calls.

Invalid evidence references trigger one retry, so the model
is called INVALID_REFERENCE_MODEL_CALLS times. Generation is
single-line bounded ASCII to avoid mandatory JSON escaping;
citation support itself remains unchanged.
"""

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

INVALID_REFERENCE_MODEL_CALLS = 2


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
        """Return an evidence context indexing the given artifact ids."""
        return {"evidence": {"artifact_context": {"index": [{"id": x} for x in ids]}}}

    def test_guided_schema_requires_an_actual_id_without_mutating_global(self) -> None:
        """Require a real evidence id and leave the global schema unchanged."""
        m = self.model()
        before = copy.deepcopy(REPORT_SCHEMA)
        body = m.payload("analysis", self.data(), REPORT_SCHEMA)
        response_format = cast("dict[str, object]", body["response_format"])
        json_schema = cast("dict[str, object]", response_format["json_schema"])
        schema = cast("dict[str, object]", json_schema["schema"])
        properties = cast("dict[str, object]", schema["properties"])
        facts = cast("dict[str, object]", properties["facts"])
        items = cast("dict[str, object]", facts["items"])
        pattern = cast("str", items["pattern"])
        assert re.fullmatch(pattern, "A bounded observation [E002].") is not None
        assert re.fullmatch(pattern, "A\nmultiline observation [E007].") is None
        assert re.fullmatch(pattern, "A single-line observation [E007].") is not None
        for text in ("An uncited observation.", "Invented reference [E003]."):
            assert re.fullmatch(pattern, text) is None
        assert before == REPORT_SCHEMA
        preserved_properties = cast("dict[str, object]", REPORT_SCHEMA["properties"])
        preserved_facts = cast("dict[str, object]", preserved_properties["facts"])
        assert "pattern" not in cast("dict[str, object]", preserved_facts["items"])
        assert m.budget_reservation(body) > 0
        cast("Mock", m.http.request).assert_not_called()

    def test_empty_index_requires_empty_verified_facts(self) -> None:
        """Force an empty fact list when the artifact index is empty."""
        m = self.model()
        body = m.payload("analysis", self.data(()), REPORT_SCHEMA)
        response_format = cast("dict[str, object]", body["response_format"])
        json_schema = cast("dict[str, object]", response_format["json_schema"])
        schema = cast("dict[str, object]", json_schema["schema"])
        properties = cast("dict[str, object]", schema["properties"])
        facts = cast("dict[str, object]", properties["facts"])
        assert facts["maxItems"] == 0
        result = f.report()
        result["facts"] = []
        cast("Mock", m.http.request).return_value = {
            "choices": [{"message": {"content": json.dumps(result)}}]
        }
        assert m.call("analysis", self.data(()), REPORT_SCHEMA, time.monotonic() + 20) == result

    def test_invalid_reference_fails_after_one_repair_and_logs_counts_not_content(self) -> None:
        """Log the invalid-reference count and omit the private fact text."""
        m = self.model()
        result = f.report()
        result["facts"] = ["PRIVATE-FACT-TEXT [E002] and [E999]"]
        request = cast("Mock", m.http.request)
        request.return_value = {"choices": [{"message": {"content": json.dumps(result)}}]}
        with (
            self.assertLogs("integrations", level="WARNING") as logs,
            pytest.raises(Failure) as caught,
        ):
            m.call("analysis", self.data(), REPORT_SCHEMA, time.monotonic() + 20)
        assert caught.value.code == "LLM_INVALID_EVIDENCE_REFERENCE"
        assert cast("Mock", m.http.request).call_count == INVALID_REFERENCE_MODEL_CALLS
        text = "\n".join(logs.output)
        assert "unknown_reference_count" in text
        assert "PRIVATE-FACT-TEXT" not in text
        assert "E999" not in text

    def test_unsupported_artifact_identity_fails_before_any_paid_call(self) -> None:
        """Reject an illegal artifact id before HTTP or budget reservation."""
        m = self.model()
        with pytest.raises(Failure, match="LLM_INVALID_EVIDENCE_CONTEXT"):
            m.call("analysis", self.data(("E001|.*",)), REPORT_SCHEMA, time.monotonic() + 20)
        cast("Mock", m.http.request).assert_not_called()
        cast("Mock", m.store).reserve_llm.assert_not_called()

    def test_missing_and_empty_evidence_indexes_are_distinct(self) -> None:
        """An explicit empty index permits no citations, unlike legacy requests."""
        assert Model.analysis_reference_ids({"evidence": {}}) is None
        assert Model.analysis_reference_ids(self.data(())) == []

    def test_impact_requires_a_known_artifact(self) -> None:
        """Keep impact claims only when their evidence identifiers are indexed."""
        evidence = {"bundle": {"model_context": self.data()["evidence"]["artifact_context"]}}
        for impact, supported in (
            ("", False),
            ("Service impact not established.", True),
            ("Publication delayed.", False),
            ("Publication delayed [E999].", False),
            ("Publication delayed [E007] [E999].", False),
            ("Oldest pending job exceeded the threshold [E007].", True),
        ):
            model = self.model()
            with patch.object(model, "call", return_value={**f.report(), "impact": impact}):
                report = cast(
                    "dict[str, object]", model.analyze(f.event(), {"candidates": []}, evidence)
                )
            assert report["impact"] == (impact if supported else "Service impact not established.")

    def test_analysis_instructions_use_real_ids_not_a_fictional_example(self) -> None:
        """Put the real artifact ids, not a fictional example, in the task."""
        m = self.model()
        captured: dict[str, object] = {}

        def call(task: object, *_args: object) -> object:
            """Capture the analysis task and answer with a valid report."""
            captured["task"] = task
            return f.report()

        object.__setattr__(m, "call", call)
        evidence = {"bundle": {"model_context": self.data()["evidence"]["artifact_context"]}}
        m.analyze(f.event(), {"candidates": []}, evidence)
        task = cast("str", captured["task"])
        assert "E002" in task
        assert "E007" in task
        assert "[E003]" not in task
        assert "facts=[]" in task


if __name__ == "__main__":
    unittest.main()
