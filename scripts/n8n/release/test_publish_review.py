"""Exercise real non-fast-forward races without touching live GitOps."""

import os
import tempfile
import unittest
from pathlib import Path

from publish_review import EVIDENCE, git, publish


class ReviewPushTest(unittest.TestCase):
    def setUp(self):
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

    def write(self, name, content):
        path = Path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        git("add", name)
        git("commit", "-qm", content)

    def test_dev_wins_race(self):
        dev = "deploy/monori/stages/dev.yaml"
        self.write(dev, "new-dev")
        git("switch", "--detach", "-q", self.review)
        self.assertEqual(publish(), git("rev-parse", "main"))
        self.assertEqual(git("show", "main:" + dev), "new-dev")
        self.assertEqual(git("show", "main:" + EVIDENCE), "review")

    def test_competing_review_stops(self):
        self.write(EVIDENCE, "other")
        git("switch", "--detach", "-q", self.review)
        with self.assertRaisesRegex(SystemExit, "configuration changed"):
            publish()
        self.assertEqual(git("show", "main:" + EVIDENCE), "other")
