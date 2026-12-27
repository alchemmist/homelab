"""Exercise the local ledger, including a failed upload between the two engines."""

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import worker


class Ledger(unittest.TestCase):
    def test_retry(self):
        """Only a verified public report releases the next stage."""
        journal = {"run": 20261228, "sha": "f" * 40, "phase": "sweep"}
        row = {
            "user": {"login": "alchemmist"},
            "state": "open",
            "body": "<!-- mutation851 " + json.dumps(journal) + " -->",
        }
        calls = []

        def upload(path, data):
            name = path.split("/")[-1]
            calls.append(name)
            if name == "front.json" and calls.count(name) == 1:
                raise OSError("Unavailable")
            if name.endswith(".html"):
                self.assertNotIn(b"<script>", data)

        def execute(sha, scope, key):
            self.assertEqual(sha, journal["sha"])
            self.assertEqual(key, "20261228-" + sha)
            calls.append(scope)
            return {"score": 77.5, "findings": ["<script>"]}

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(worker, "ROOT", Path(tmp)),
            patch.object(worker, "WORK", Path(tmp) / "sandbox"),
            patch.object(
                worker, "urlopen", side_effect=lambda *a, **kw: io.BytesIO(json.dumps(row).encode())
            ),
            patch.object(worker, "upload", side_effect=upload),
            patch.object(worker, "execute", side_effect=execute),
        ):
            with self.assertRaises(OSError):
                worker.tick()
            self.assertNotIn("back", calls)
            worker.tick()
            worker.tick()
            self.assertEqual(calls.count("front"), 1)
            self.assertEqual(calls.count("back"), 1)
            self.assertEqual(calls.count("summary.json"), 1)
            self.assertEqual(calls[-3:], ["back.html", "back.json", "summary.json"])

    def test_persistent_failure(self):
        """Three failed attempts pause two hours without resetting the liveness alarm."""
        state = {"run": 20261228, "sha": "a" * 40}
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(worker, "ROOT", Path(tmp)),
            patch.object(worker, "WORK", Path(tmp) / "sandbox"),
            patch.object(worker, "upload") as upload,
            patch.object(worker, "execute", side_effect=RuntimeError("test")) as execute,
        ):
            for _ in range(3):
                with self.assertRaises(RuntimeError):
                    worker.run(state)
            worker.run(state)
            self.assertEqual(upload.call_count, 3)
            self.assertEqual(execute.call_count, 3)
