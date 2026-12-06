"""Synthetic decisions must not promote Git or rehearsals into outage evidence."""

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import cast

import pytest

from ci.quality.public_canary_report import GATES, build_report


def _g(value: object) -> "dict[str, object]":
    """Narrow one report mapping for direct assertions."""
    return cast("dict[str, object]", value)


def _l(value: object) -> "list[object]":
    """Narrow one report list for direct assertions."""
    return cast("list[object]", value)


class CanaryReportTests(unittest.TestCase):
    """Fail the synthetic canary closed unless every gate carries real evidence."""

    def fixture(self) -> "dict[str, object]":
        """Build one fully-passing synthetic input for mutation by tests."""
        data: dict[str, object] = {"synthetic": True}
        for gate in GATES:
            data[gate] = {"status": "pass", "evidence": "fixture:" + gate}
        return data

    def test_complete_synthetic_success_never_authorizes_publication(self) -> None:
        """A passing rehearsal still decides rehearsal-only, never publication."""
        report = build_report(self.fixture())
        assert report["decision"] == "rehearsal-only"
        assert _l(report["no_go_reasons"])
        assert not report["publication_authorized"]
        assert not report["live_readiness_established"]

    def test_every_class_is_independently_required(self) -> None:
        """Each blocked gate contributes its own no-go reason."""
        replacements: list[dict[str, object] | None] = [
            None,
            {},
            {"status": "pass"},
            {"status": "pass", "evidence": " "},
            {"status": "fail", "evidence": "fixture"},
        ]
        for gate in GATES:
            for replacement in replacements:
                with self.subTest(gate=gate, replacement=replacement):
                    data = self.fixture()
                    data[gate] = replacement
                    report = build_report(data)
                    assert report["decision"] == "no-go"
                    assert any(
                        gate + ":" in cast("str", reason) for reason in _l(report["no_go_reasons"])
                    )

    def test_reject_non_synthetic_inputs(self) -> None:
        """Only explicitly synthetic mappings are accepted."""
        sample: list[object] = [None, [], {}, {"synthetic": 1}, {"synthetic": False}]
        for data in sample:
            with (
                self.subTest(data=data),
                pytest.raises(
                    ValueError, match=re.escape("Only explicitly synthetic inputs are accepted")
                ),
            ):
                build_report(data)

    def test_cli_success_is_not_rollout_permission(self) -> None:
        """The CLI exits nonzero even when the rendered decision is rehearsal-only."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.json"
            path.write_text(json.dumps(self.fixture()))
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "ci.quality.public_canary_report",
                    str(path),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
        assert result.returncode == 1
        assert _g(json.loads(result.stdout))["decision"] == "rehearsal-only"


if __name__ == "__main__":
    unittest.main()
