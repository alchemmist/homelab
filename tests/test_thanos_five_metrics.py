"""Tests for the Thanos five-minute bucket metrics exporter."""

import importlib.util
import sys
import tempfile
import time
import unittest
from pathlib import Path

FIVE_SOURCE = Path(__file__).resolve().parents[1] / "charts/thanos/files/five_metrics.py"
sys.path.insert(0, str(FIVE_SOURCE.parent))
FIVE_SPEC = importlib.util.spec_from_file_location("five_metrics", FIVE_SOURCE)
FIVE = importlib.util.module_from_spec(FIVE_SPEC)
FIVE_SPEC.loader.exec_module(FIVE)
sys.path.pop(0)


HEADROOM = 'socrat_five_bucket_available_bytes{backing_node="socrat-0"}'
ALLOCATION = 'socrat_metrics_directory_bytes{node="socrat-0",role="shelf"'


class MetricsLineTest(unittest.TestCase):
    """Render the headroom and cached allocation gauges from the shared 5m bucket."""

    def test_allocation_gauge_tracks_a_fresh_sample(self) -> None:
        """A recent sample renders both the headroom and the cached allocation gauge."""
        with tempfile.TemporaryDirectory() as tmp:
            lines = FIVE.metrics_lines(tmp, [(time.monotonic(), 4096)])
            assert lines[0].startswith(HEADROOM), lines
            assert lines[1].startswith(ALLOCATION), lines
            assert lines[1].rstrip().endswith("4096"), lines

    def test_stale_sample_drops_the_allocation_gauge(self) -> None:
        """Serve only headroom once the cached sample is older than the validity window."""
        with tempfile.TemporaryDirectory() as tmp:
            old = time.monotonic() - FIVE.SAMPLE_VALID_SECONDS - 1
            lines = FIVE.metrics_lines(tmp, [(old, 123)])
            assert len(lines) == 1, lines
            assert lines[0].startswith(HEADROOM), lines


if __name__ == "__main__":
    unittest.main()
