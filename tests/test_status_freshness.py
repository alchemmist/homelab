"""Synthetic offline status freshness acceptance checks."""

import importlib.util
import unittest
from pathlib import Path
from typing import cast

SPEC = importlib.util.spec_from_file_location(
    "status_freshness", Path(__file__).resolve().parents[1] / "scripts/status_freshness.py"
)
assert SPEC is not None
assert SPEC.loader is not None
freshness = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(freshness)


class StatusFreshnessTests(unittest.TestCase):
    """Offline acceptance of advancing-history semantics with synthetic fixtures."""

    def test_advancing_history(self) -> None:
        assert freshness.accepts_advancing_history(
            [
                {"observed_at": 100, "history_at": 90, "status": 1},
                {"observed_at": 110, "history_at": 100, "status": 1},
            ]
        )

    def test_public_endpoint_history(self) -> None:
        def result(second: int, *, success: bool = True) -> dict[str, object]:
            return {"timestamp": f"1970-01-01T00:01:{second:02d}Z", "success": success}

        def sample(
            observed: int, results: list[dict[str, object]], key: str = "public_status"
        ) -> dict[str, object]:
            return {"observed_at": observed, "endpoint": {"key": key, "results": results}}

        first = sample(100, [result(30), result(20)])
        second = sample(110, [result(40), result(20), result(30)])
        assert freshness.accepts_advancing_history([first, second])
        rejected = (
            sample(110, [result(20), result(30)]),  # reordered cached history
            sample(110, [result(30), result(30)]),  # repeated cached history
            sample(110, [result(40)], key="other"),
            sample(110, [result(51)]),  # future
            sample(110, [result(40), result(40, success=False)]),
            sample(110, [result(40, success=False), result(30)]),
        )
        for bad in rejected:
            with self.subTest(bad=bad):
                assert not freshness.accepts_advancing_history([first, bad])

    def test_cached_success_and_invalid_evidence(self) -> None:
        first: dict[str, object] = {"observed_at": 100, "history_at": 90, "status": 1}
        changes: tuple[dict[str, object], ...] = (
            {"history_at": 90},
            {"history_at": 89},
            {"history_at": 111},
            {"history_at": -100},
            {"history_at": float("nan")},
            {"status": True},
            {"status": 0},
            {"observed_at": 100},
        )
        for change in changes:
            second = {"observed_at": 110, "history_at": 100, "status": 1}
            second.update(cast("dict[str, int]", change))
            with self.subTest(changes=change):
                assert not freshness.accepts_advancing_history([first, second])
        batches: tuple[list[dict[str, object]] | None, ...] = ([], [first], [first] * 33, None)
        for samples in batches:
            assert not freshness.accepts_advancing_history(samples)


if __name__ == "__main__":
    unittest.main()
