import unittest

from ci.quality.dns_cache_rollback import validate


class CacheRollbackTests(unittest.TestCase):
    def bundle(self):
        return {"old": {"monori.alchemmist.xyz": ["109.173.40.247", "109.120.141.60"]},
                "new": {"monori.alchemmist.xyz": ["91.189.82.238"]},
                "checks": [{"host": "monori.alchemmist.xyz", "destination": d,
                            "observed_at": 1000, "reachable": True,
                            "reference": "offline-fixture"} for d in ("109.173.40.247", "109.120.141.60", "91.189.82.238")]}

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
        for replacement in ({}, {"other.example": ["91.189.82.238"]}, {"monori.alchemmist.xyz": []}):
            data = self.bundle()
            data["new"] = replacement
            self.assertTrue(validate(data, now=1000))

    def test_omitted_destination_and_mixed_host_rejected(self):
        data = self.bundle()
        data["old"]["monori.alchemmist.xyz"].pop()
        data["checks"].pop(1)
        self.assertTrue(validate(data, now=1000))
        data = self.bundle()
        data["checks"].append(dict(data["checks"][0], host="other.example"))
        self.assertTrue(validate(data, now=1000))

    def test_window_boundary(self):
        self.assertEqual(validate(self.bundle(), now=1300), [])
        self.assertTrue(validate(self.bundle(), now=1301))
