import unittest

from ci.quality.dns_cache_rollback import validate


class CacheRollbackTests(unittest.TestCase):
    def bundle(self):
        return {"old": {"app.example": ["old"]},
                "new": {"app.example": ["new"]},
                "checks": [{"host": "app.example", "destination": d,
                            "observed_at": 1000, "reachable": True,
                            "reference": "offline-fixture"} for d in ("old", "new")]}

    def test_both_destinations_required(self):
        data = self.bundle()
        self.assertEqual(validate(data, now=1000), [])
        data["checks"].pop()
        data["ttl_elapsed"] = True
        self.assertTrue(validate(data, now=1000))

    def test_failed_stale_future_and_ambiguous_evidence(self):
        for field, value in (("reachable", False), ("reachable", 1),
                             ("observed_at", 0), ("observed_at", 1001),
                             ("reference", "")):
            with self.subTest(field=field, value=value):
                data = self.bundle()
                data["checks"][0][field] = value
                self.assertTrue(validate(data, now=1000))
        data = self.bundle()
        data["checks"].append(data["checks"][0].copy())
        self.assertTrue(validate(data, now=1000))

    def test_scope_and_empty_destinations_rejected(self):
        for replacement in ({}, {"other.example": ["new"]}, {"app.example": []}):
            data = self.bundle()
            data["new"] = replacement
            self.assertTrue(validate(data, now=1000))

    def test_shared_destination_needs_one_check(self):
        data = self.bundle()
        data["new"] = data["old"]
        data["checks"].pop()
        self.assertEqual(validate(data, now=1300), [])
        self.assertTrue(validate(data, now=1301))
