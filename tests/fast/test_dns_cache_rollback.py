"""Offline checks for the DNS cache-overlap evidence gate."""

import unittest

from ci.quality.dns_cache_rollback import validate


def view(payload: object) -> "dict[str, object]":
    """Narrow an untyped evidence bundle before indexed access."""
    if not isinstance(payload, dict):
        msg = f"expected an evidence object, got {type(payload).__name__}"
        raise TypeError(msg)
    return payload


def entries(payload: object) -> "list[object]":
    """Narrow an untyped evidence list before indexed access."""
    if not isinstance(payload, list):
        msg = f"expected an evidence list, got {type(payload).__name__}"
        raise TypeError(msg)
    return payload


class CacheRollbackTests(unittest.TestCase):
    """Cache-overlap gate behavior for replica rollback evidence."""

    def bundle(self) -> "dict[str, object]":
        """Build the canonical monori rollback evidence fixture."""
        return {
            "old": {"monori.alchemmist.xyz": ["109.173.40.247", "109.120.141.60"]},
            "new": {"monori.alchemmist.xyz": ["91.189.82.238"]},
            "checks": [
                {
                    "host": "monori.alchemmist.xyz",
                    "destination": d,
                    "observed_at": 1000,
                    "reachable": True,
                    "reference": "offline-fixture",
                }
                for d in ("109.173.40.247", "109.120.141.60", "91.189.82.238")
            ],
        }

    def test_both_destinations_required(self) -> None:
        """Both entrances need fresh positive evidence before activation."""
        data = self.bundle()
        assert validate(data, now=1000) == []
        entries(data["checks"]).pop()
        data["ttl_elapsed"] = True
        assert validate(data, now=1000)

    def test_failed_stale_future_and_ambiguous_evidence(self) -> None:
        """Failed, stale, future and ambiguous evidence all fail closed."""
        for field, value in (
            ("reachable", False),
            ("reachable", 1),
            ("observed_at", 0),
            ("observed_at", 1001),
            ("reference", ""),
        ):
            with self.subTest(field=field, value=value):
                data = self.bundle()
                first_check = view(entries(data["checks"])[0])
                first_check[field] = value
                assert validate(data, now=1000)
        data = self.bundle()
        first = view(entries(data["checks"])[0])
        entries(data["checks"]).append(dict(first))
        assert validate(data, now=1000)

    def test_scope_and_empty_destinations_rejected(self) -> None:
        """Evidence outside the managed scope never passes the gate."""
        replacements: tuple[dict[str, object], ...] = (
            {},
            {"other.example": ["91.189.82.238"]},
            {"monori.alchemmist.xyz": []},
        )
        for replacement in replacements:
            data = self.bundle()
            data["new"] = replacement
            assert validate(data, now=1000)

    def test_omitted_destination_and_mixed_host_rejected(self) -> None:
        """Omitted destinations and mixed hosts are rejected."""
        data = self.bundle()
        old_map = view(data["old"])
        entries(old_map["monori.alchemmist.xyz"]).pop()
        entries(data["checks"]).pop(1)
        assert validate(data, now=1000)
        data = self.bundle()
        first = view(entries(data["checks"])[0])
        entries(data["checks"]).append(dict(first, host="other.example"))
        assert validate(data, now=1000)

    def test_window_boundary(self) -> None:
        """Evidence exactly at the window edge still counts as fresh."""
        assert validate(self.bundle(), now=1300) == []
        assert validate(self.bundle(), now=1301)
