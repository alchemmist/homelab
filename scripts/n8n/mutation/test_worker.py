"""Exercise the local ledger, including a failed upload between the two engines."""

import io
import json
import tempfile
import unittest
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

if TYPE_CHECKING:
    from scripts.n8n.mutation import worker
else:
    import worker


class Ledger(unittest.TestCase):
    """Check retry and checkpoint behaviour without running the engines."""

    def test_retry(self) -> None:
        """Only a verified public report releases the next stage."""
        journal = {"run": 20261228, "sha": "f" * 40, "phase": "sweep"}
        row = {
            "user": {"login": "alchemmist"},
            "state": "open",
            "body": "<!-- mutation851 " + json.dumps(journal) + " -->",
        }
        calls: list[str] = []

        def upload(path: str, data: bytes) -> None:
            name = path.rsplit("/", 1)[-1]
            calls.append(name)
            if name == "front.json" and calls.count(name) == 1:
                msg = "Unavailable"
                raise OSError(msg)
            if name.endswith(".html") and b"<script>" in data:
                self.fail("Unexpected b'<script>'")

        def execute(sha: str, scope: str, key: str) -> dict[str, object]:
            if sha != journal["sha"]:
                self.fail("Unexpected sha")
            if key != "20261228-" + sha:
                self.fail("Unexpected key")
            calls.append(scope)
            return {"score": 77.5, "findings": ["<script>"]}

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(worker, "ROOT", Path(tmp)),
            patch.object(worker, "WORK", Path(tmp) / "sandbox"),
            patch.object(
                worker,
                "urlopen",
                side_effect=lambda *_a, **_kw: io.BytesIO(json.dumps(row).encode()),
            ),
            patch.object(worker, "upload", side_effect=upload),
            patch.object(worker, "execute", side_effect=execute),
        ):
            try:
                worker.tick()
            except OSError:
                pass
            else:
                self.fail("Expected OSError")
            if "back" in calls:
                self.fail("Unexpected 'back'")
            worker.tick()
            worker.tick()
            self._check_completion(calls)

    def _check_completion(self, calls: list[str]) -> None:
        for stage in ("front", "back", "summary.json"):
            if calls.count(stage) != 1:
                self.fail(f"Expected one {stage} in {calls}")
        if calls[-3:] != ["back.html", "back.json", "summary.json"]:
            self.fail(f"Unexpected final uploads: {calls[-3:]}")

    def test_persistent_failure(self) -> None:
        """Three failed attempts pause two hours without resetting the liveness alarm."""
        state: dict[str, object] = {"run": 20261228, "sha": "a" * 40}
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(worker, "ROOT", Path(tmp)),
            patch.object(worker, "WORK", Path(tmp) / "sandbox"),
            patch.object(worker, "upload") as upload,
            patch.object(worker, "execute", side_effect=RuntimeError("test")) as execute,
        ):
            attempts = 3
            for _ in range(attempts):
                try:
                    worker.run(state)
                except RuntimeError:
                    pass
                else:
                    self.fail("Expected RuntimeError")
            worker.run(state)
            if upload.call_count != attempts:
                self.fail("Unexpected upload.call_count")
            if execute.call_count != attempts:
                self.fail("Unexpected execute.call_count")
