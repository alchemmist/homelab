"""Synthetic decisions must not promote Git or rehearsals into outage evidence."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from ci.quality.public_canary_report import GATES, build_report


class CanaryReportTests(unittest.TestCase):
    def fixture(self):
        return {"synthetic": True, **{
            gate: {"status": "pass", "evidence": "fixture:" + gate}
            for gate in GATES}}

    def test_complete_synthetic_success_never_authorizes_publication(self):
        report = build_report(self.fixture())
        self.assertEqual(report["decision"], "rehearsal-only")
        self.assertTrue(report["no_go_reasons"])
        self.assertFalse(report["publication_authorized"])
        self.assertFalse(report["live_readiness_established"])

    def test_every_class_is_independently_required(self):
        for gate in GATES:
            for replacement in (None, {}, {"status": "pass"},
                                {"status": "pass", "evidence": " "},
                                {"status": "fail", "evidence": "fixture"}):
                with self.subTest(gate=gate, replacement=replacement):
                    data = self.fixture()
                    data[gate] = replacement
                    report = build_report(data)
                    self.assertEqual(report["decision"], "no-go")
                    self.assertTrue(any(gate + ":" in reason
                                        for reason in report["no_go_reasons"]))

    def test_reject_non_synthetic_inputs(self):
        for data in (None, [], {}, {"synthetic": 1}, {"synthetic": False}):
            with self.assertRaises(ValueError):
                build_report(data)

    def test_cli_success_is_not_rollout_permission(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.json"
            path.write_text(json.dumps(self.fixture()))
            result = subprocess.run(
                [sys.executable, "-m", "ci.quality.public_canary_report", str(path)],
                capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout)["decision"], "rehearsal-only")
