"""Synthetic offline status freshness acceptance checks."""
import importlib.util
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    'status_freshness', Path(__file__).resolve().parents[1] / 'scripts/status_freshness.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class StatusFreshnessTests(unittest.TestCase):
    def test_advancing_history(self):
        self.assertTrue(module.accepts_advancing_history([
            dict(observed_at=100, history_at=90, status=1),
            dict(observed_at=110, history_at=100, status=1)]))

    def test_cached_success_and_invalid_evidence(self):
        first = dict(observed_at=100, history_at=90, status=1)
        for changes in ({'history_at': 90}, {'history_at': 89},
                        {'history_at': 111}, {'history_at': -100},
                        {'history_at': float('nan')}, {'status': True},
                        {'status': 0}, {'observed_at': 100}):
            second = dict(observed_at=110, history_at=100, status=1)
            second.update(changes)
            with self.subTest(changes=changes):
                self.assertFalse(module.accepts_advancing_history([first, second]))
        for samples in ([], [first], [first] * 33, None):
            self.assertFalse(module.accepts_advancing_history(samples))


if __name__ == '__main__':
    unittest.main()
