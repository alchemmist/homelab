"""Synthetic offline status freshness acceptance checks."""
import importlib.util
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "status_freshness", Path(__file__).resolve().parents[2] / "scripts/status_freshness.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class StatusFreshnessTests(unittest.TestCase):
    def test_advancing_history(self):
        self.assertTrue(module.accepts_advancing_history([
            dict(observed_at=100, history_at=90, status=1),
            dict(observed_at=110, history_at=100, status=1)]))

    def test_public_endpoint_history(self):
        def result(second, success=True):
            return dict(timestamp=f"1970-01-01T00:01:{second:02d}Z", success=success)

        def sample(observed, results, key="public_status"):
            return dict(observed_at=observed, endpoint=dict(key=key, results=results))

        first = sample(100, [result(30), result(20)])
        second = sample(110, [result(40), result(20), result(30)])
        self.assertTrue(module.accepts_advancing_history([first, second]))
        for bad in (
            sample(110, [result(20), result(30)]),  # reordered cached history
            sample(110, [result(30), result(30)]),  # repeated cached history
            sample(110, [result(40)], key="other"),
            sample(110, [result(51)]),  # future
            sample(110, [result(40), result(40, False)]),
            sample(110, [result(40, False), result(30)]),
        ):
            with self.subTest(bad=bad):
                self.assertFalse(module.accepts_advancing_history([first, bad]))

    def test_cached_success_and_invalid_evidence(self):
        first = dict(observed_at=100, history_at=90, status=1)
        for changes in ({"history_at": 90}, {"history_at": 89},
                        {"history_at": 111}, {"history_at": -100},
                        {"history_at": float("nan")}, {"status": True},
                        {"status": 0}, {"observed_at": 100}):
            second = dict(observed_at=110, history_at=100, status=1)
            second.update(changes)
            with self.subTest(changes=changes):
                self.assertFalse(module.accepts_advancing_history([first, second]))
        for samples in ([], [first], [first] * 33, None):
            self.assertFalse(module.accepts_advancing_history(samples))


if __name__ == "__main__":
    unittest.main()
