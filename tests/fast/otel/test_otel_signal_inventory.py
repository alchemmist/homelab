"""Tests for the OpenTelemetry signal inventory."""

import importlib.util
import json
import unittest
from datetime import UTC
from pathlib import Path
from typing import cast

import pytest

SAMPLED_BYTES_PER_SECOND = 2
MERGED_NODES = 4
ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location(
    "signal_inventory", ROOT / "scripts/otel-signal-inventory.py"
)
assert SPEC is not None
assert SPEC.loader is not None
SIGNALS = importlib.util.module_from_spec(SPEC)
cast("importlib.machinery.SourceFileLoader", SPEC.loader).exec_module(SIGNALS)


class SignalInventoryTests(unittest.TestCase):
    """Check the signal inventory's accounting rules."""

    def test_observations_are_not_a_capacity_approval(self) -> None:
        """Observations are not a capacity approval."""
        pods = {
            "windowSeconds": 600,
            "sources": [
                {
                    "measurementAvailable": True,
                    "bytes": 1200,
                    "lines": 10,
                    "truncated": False,
                }
            ],
        }
        journals = {
            node: {"systemJournalAccessVerified": True}
            for node in ["socrat-0", "socrat-1", "socrat-2", "socrat-3"]
        }
        result = SIGNALS.summarize(pods, journals)
        assert result["observedContainerBytesPerSecond"] == SAMPLED_BYTES_PER_SECOND
        assert result["observedSourcesReadable"]
        assert not result["logRatesComplete"]
        assert not result["traceRateMeasured"]
        assert not result["diskProjectionVerified"]
        assert not result["rawLogBodiesPersisted"]
        assert result["countsAreLowerBounds"]

    def test_truncation_unavailable_logs_and_journal_gaps_are_explicit(self) -> None:
        """Truncation unavailable logs and journal gaps are explicit."""
        pods = {
            "windowSeconds": 600,
            "sources": [
                {
                    "measurementAvailable": True,
                    "bytes": 1048576,
                    "lines": 10,
                    "truncated": True,
                },
                {"measurementAvailable": False, "reason": "api-unavailable"},
            ],
        }
        result = SIGNALS.summarize(pods, {"socrat-0": {"systemJournalAccessVerified": False}})
        assert result["truncatedContainerCount"] == 1
        assert result["unavailableContainerCount"] == 1
        assert not result["observedSourcesReadable"]

    def test_empty_sources_and_missing_nodes_cannot_pass(self) -> None:
        """Empty sources and missing nodes cannot pass."""
        result = SIGNALS.summarize({"windowSeconds": 600, "sources": []}, {})
        assert not result["observedSourcesReadable"]

    def test_zero_measurement_window_is_rejected(self) -> None:
        """Zero measurement window is rejected."""
        with pytest.raises(ValueError, match="Measurement window must be positive"):
            SIGNALS.summarize({"windowSeconds": 0, "sources": []}, {})

    def test_probe_returns_counts_not_log_contents_or_env_values(self) -> None:
        """Probe returns counts not log contents or env values."""
        assert "'body':" not in SIGNALS.POD_PROBE
        assert "'bytes':size" in SIGNALS.POD_PROBE
        assert "entry['name']" in SIGNALS.POD_PROBE
        assert "entry['value']" not in SIGNALS.POD_PROBE
        assert "stderr=subprocess.DEVNULL" in SIGNALS.POD_PROBE
        compile(SIGNALS.POD_PROBE, "pod_probe", "exec")
        compile(SIGNALS.JOURNAL_PROBE, "journal_probe", "exec")


if __name__ == "__main__":
    unittest.main()


class PrivilegedJournalTests(unittest.TestCase):
    """Verify privileged journal evidence collection requirements."""

    def evidence(self, directory: "Path", **updates: "object") -> None:
        """Return a fixture evidence document with updates applied."""
        from datetime import datetime

        document = {
            "schemaVersion": 1,
            "collectedAt": datetime.now(UTC).isoformat(),
            "windowSeconds": 600,
            "records": 2,
            "serializedBytes": 100,
            "messageBytes": 20,
            "invalidRecords": 0,
            "rootAccessVerified": True,
            "systemJournalReadSucceeded": True,
            "truncated": False,
            "rawLogBodiesPersisted": False,
            "productionModified": False,
        }
        document.update(updates)
        for node in ["socrat-0", "socrat-1", "socrat-2", "socrat-3"]:
            path = directory / (node + ".json")
            path.write_text(json.dumps(document))
            path.chmod(0o600)

    def test_merges_only_whitelisted_counts(self) -> None:
        """Merges only whitelisted counts."""
        import tempfile

        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            self.evidence(directory, MESSAGE="not-persisted-in-report")
            result = SIGNALS.privileged_journals(directory)
            assert len(result) == MERGED_NODES
            assert all(item["systemJournalAccessVerified"] for item in result.values())
            assert "not-persisted-in-report" not in str(result)

    def test_stale_or_incomplete_evidence_is_rejected(self) -> None:
        """Stale or incomplete evidence is rejected."""
        import tempfile

        with self.subTest(case="stale timestamp"), tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            self.evidence(directory, collectedAt="2020-01-01T00:00:00+00:00")
            with pytest.raises(ValueError, match="stale or has an invalid timestamp"):
                SIGNALS.privileged_journals(directory)
        with self.subTest(case="incomplete read"), tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            self.evidence(directory, truncated=True)
            with pytest.raises(ValueError, match="does not establish a complete privileged"):
                SIGNALS.privileged_journals(directory)
        with self.subTest(case="unprivileged"), tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            self.evidence(directory, rootAccessVerified=False)
            with pytest.raises(ValueError, match="does not establish a complete privileged"):
                SIGNALS.privileged_journals(directory)
        with self.subTest(case="invalid records"), tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            self.evidence(directory, invalidRecords=1)
            with pytest.raises(ValueError, match="Unsupported or incomplete journal"):
                SIGNALS.privileged_journals(directory)
        with self.subTest(case="non-integer counts"), tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            self.evidence(directory, records=True)
            with pytest.raises(ValueError, match="must be nonnegative integers"):
                SIGNALS.privileged_journals(directory)

    def test_public_evidence_file_is_rejected(self) -> None:
        """Public evidence file is rejected."""
        import tempfile

        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            self.evidence(directory)
            (directory / "socrat-0.json").chmod(0o644)
            with pytest.raises(ValueError, match="must be private regular files"):
                SIGNALS.privileged_journals(directory)


class ActiveLogSourceTests(unittest.TestCase):
    """Active counts must not hide historical evidence gaps."""

    def test_historical_unavailable_sources_are_not_hidden_by_active_counts(
        self,
    ) -> None:
        """Historical unavailable sources are not hidden by active counts."""
        data = {
            "windowSeconds": 600,
            "sources": [
                {
                    "containerState": "running",
                    "measurementAvailable": True,
                    "bytes": 100,
                    "truncated": False,
                },
                {"containerState": "terminated", "measurementAvailable": False},
            ],
        }
        report = SIGNALS.summarize(data, {})
        assert report["unavailableContainerCount"] == 1
        assert report["activeUnavailableContainerCount"] == 0
        assert report["activeLogAPIsReadable"]
        assert not report["observedSourcesReadable"]
        assert not report["logRatesComplete"]

    def test_missing_active_or_unknown_state_does_not_pass(self) -> None:
        """Missing active or unknown state does not pass."""
        for sources in [
            [{"containerState": "running", "measurementAvailable": False}],
            [
                {
                    "containerState": "running",
                    "measurementAvailable": True,
                    "bytes": 1,
                    "truncated": False,
                },
                {"measurementAvailable": False},
            ],
        ]:
            assert not SIGNALS.summarize({"windowSeconds": 600, "sources": sources}, {})[
                "activeLogAPIsReadable"
            ]
