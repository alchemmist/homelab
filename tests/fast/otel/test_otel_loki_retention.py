"""Tests for the OpenTelemetry Loki retention script."""

import importlib.util
import json
import unittest
from pathlib import Path
from typing import override

import pytest

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("retention", ROOT / "scripts/otel-loki-retention.py")
if spec is None or spec.loader is None:
    failure = "retention module spec could not be loaded"
    raise ImportError(failure)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class RetentionTests(unittest.TestCase):
    """Check Loki retention policy against the deployed configuration."""

    @override
    def setUp(self) -> None:
        """Load the reviewed retention policy."""
        self.policy = json.loads(m.POLICY.read_text())

    def test_copies_and_defaults(self) -> None:
        """Config copies match and default severity rules render."""
        text = m.COPIES[0].read_text()
        assert text == m.COPIES[1].read_text()
        assert text == m.render(text, self.policy)
        fallback, rules = m.rules(self.policy)
        expected_fallback_burst = 336
        assert fallback == expected_fallback_burst
        assert (10, '{severity="unknown"}', 336) in rules
        assert (10, '{severity="debug"}', 72) in rules
        assert (10, '{severity="warn"}', 336) in rules
        assert "k8s.namespace.name, severity]" in text

    def test_service_beats_severity(self) -> None:
        """Service-level retention beats severity defaults."""
        self.policy["services"] = {"example": {"debug": 48, "error": 336}}
        _, rules = m.rules(self.policy)
        assert (100, '{service_name="example",severity="debug"}', 48) in rules
        assert len({(p, s) for p, s, _ in rules}) == len(rules)

    def test_reject_invalid_and_unmeasured_long_retention(self) -> None:
        """Invalid or unmeasured long retentions are rejected."""
        for value in (0, 23, 8761, True, "72", 8760):
            with self.subTest(value=value):
                self.policy["severityHours"]["error"] = value
                with pytest.raises(ValueError, match=r"\w"):
                    m.rules(self.policy)

    def approval(self) -> dict[str, object]:
        """Build a complete capacity approval record."""
        return {
            "measuredAt": "2026-11-04",
            "evidence": "reviewed 7d report",
            "approvedBy": "operator",
            "budgetBytes": 100000,
            "projectedBytes": 10000,
            "measuredAllocatedBytes": 1000,
            "filesystemCapacityBytes": 1000000,
            "filesystemAvailableBytes": 800000,
            "otherWorkloadsReserveBytes": 10000,
            "transientReserveBytes": 1000,
            "dailyGrowthUpperBytes": 100,
            "sampleSeconds": 604800,
        }

    def test_any_extension_needs_approval(self) -> None:
        """Any retention extension needs an approval."""
        for level in m.LEVELS - {"unknown"}:
            for value in (337, 720):
                with self.subTest(level=level, value=value):
                    policy = json.loads(m.POLICY.read_text())
                    policy["severityHours"][level] = value
                    with pytest.raises(ValueError, match=r"\w"):
                        m.rules(policy)
        self.policy["services"] = {"example": {"debug": 337}}
        with pytest.raises(ValueError, match=r"\w"):
            m.rules(self.policy)

    def test_capacity_gate(self) -> None:
        """The capacity gate validates approval measurements."""
        self.policy["capacityApproval"] = self.approval()
        self.policy["severityHours"]["warn"] = 720
        m.rules(self.policy)
        for key, value in [
            ("sampleSeconds", 120),
            ("projectedBytes", 7999),
            ("budgetBytes", 900000),
            ("dailyGrowthUpperBytes", True),
            ("approvedBy", " "),
            ("filesystemAvailableBytes", 1000),
        ]:
            with self.subTest(key=key):
                self.policy["capacityApproval"] = self.approval()
                self.policy["capacityApproval"][key] = value
                with pytest.raises(ValueError, match=r"\w"):
                    m.rules(self.policy)

    def test_unknown_and_fallback_preserved(self) -> None:
        """Unknown tiers and the fallback are preserved and required."""
        for field in ("fallback", "unknown", "service"):
            policy = json.loads(m.POLICY.read_text())
            if field == "fallback":
                policy["fallbackHours"] = 168
            elif field == "unknown":
                policy["severityHours"]["unknown"] = 168
            else:
                policy["services"] = {"example": {"unknown": 168}}
            with pytest.raises(ValueError, match=r"\w"):
                m.rules(policy)

    def test_reject_selector_injection(self) -> None:
        """Selector injection is rejected."""
        self.policy["services"] = {'bad"}': {"error": 336}}
        with pytest.raises(ValueError, match=r"\w"):
            m.rules(self.policy)


if __name__ == "__main__":
    unittest.main()
