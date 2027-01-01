"""Exercise real non-fast-forward races without touching live GitOps."""

import os
import tempfile
import unittest
from pathlib import Path
from typing import override

from scripts.n8n.release.publish_review import EVIDENCE, git, publish


class ReviewPushTest(unittest.TestCase):
    """Exercise the local Git remote under concurrent writes."""

    @override
    def setUp(self) -> None:
        """Create a local remote and detached review commit."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(folder.name)
        git("init", "-q", "-b", "main")
        git("config", "user.email", "operator@example.org")
        git("config", "user.name", "Operator")
        git("config", "commit.gpgsign", "false")
        git("commit", "--allow-empty", "-qm", "base")
        git("remote", "add", "origin", ".")
        git("switch", "--detach", "-q")
        self.write(EVIDENCE, "review")
        self.review = git("rev-parse", "HEAD")
        git("switch", "-q", "main")

    def write(self, name: str, content: str) -> None:
        """Commit one file in the disposable repository."""
        path = Path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        git("add", name)
        git("commit", "-qm", content)

    def test_dev_wins_race(self) -> None:
        """Preserve a concurrent dev promotion."""
        dev = "deploy/monori/stages/dev.yaml"
        self.write(dev, "new-dev")
        git("switch", "--detach", "-q", self.review)
        if publish() != git("rev-parse", "main"):
            self.fail("Unexpected remote evidence or history")
        if git("show", "main:" + dev) != "new-dev":
            self.fail("Unexpected remote evidence or history")
        if git("show", "main:" + EVIDENCE) != "review":
            self.fail("Unexpected remote evidence or history")

    def test_competing_review_stops(self) -> None:
        """Reject conflicting review evidence."""
        self.write(EVIDENCE, "other")
        git("switch", "--detach", "-q", self.review)
        try:
            publish()
        except SystemExit as exc:
            if "configuration changed" not in str(exc):
                raise
        else:
            self.fail("Expected a conflicting review to stop publication")
        if git("show", "main:" + EVIDENCE) != "other":
            self.fail("Unexpected remote evidence or history")
