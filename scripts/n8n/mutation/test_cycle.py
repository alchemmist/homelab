"""Offline lifecycle acceptance; never contact GitHub or invoke a real model."""

import sys
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "charts/openhands/files/steward"))
import mutation_bridge as m


class Cycle(unittest.TestCase):
    def test_multi_day(self):
        s = {"phase": "idle"}
        now = datetime(2026, 12, 27, 22, 0, tzinfo=UTC)
        sha = "a" * 40
        pr = {
            "number": 92,
            "head": {"ref": "mutation-851-20261228", "sha": sha},
            "base": {"ref": "main"},
            "state": "open",
            "merged": False,
            "draft": False,
        }
        comments = []

        def api(path, body=None):
            if path == "git/ref/heads/main":
                return {"object": {"sha": sha}}
            if path.startswith("issues/851/comments?"):
                return comments
            if path == "issues/851/comments":
                comments.append(
                    dict(body, user={"login": "alchemmist"}, issue_url="/monori/issues/851", id=901)
                )
                return comments[-1]
            if path == "issues/comments/901":
                return comments[0]
            if path == "pulls/92":
                return pr
            if path == "issues/92/comments":
                return {}
            raise AssertionError(path)

        def tick():
            return m.control("/mutation/tick", {})

        with (
            patch.object(m, "journal", side_effect=s.copy),
            patch.object(m, "save", side_effect=s.update),
            patch.object(m.b, "api", side_effect=api),
            patch.object(m, "datetime") as clock,
            patch.object(m, "fetch") as fetch,
            patch.object(m, "launch", return_value="running") as launch,
            patch.object(m.b, "owned", return_value=pr),
            patch.object(m.b, "agent") as publisher,
        ):
            clock.now.return_value = now
            tick()
            self.assertEqual(s["phase"], "sweep")
            clock.now.return_value = now.replace(day=29)
            fetch.side_effect = [None, {"time": m.time.time()}]
            tick()
            self.assertEqual(s["run"], 20261228)
            fetch.side_effect = None
            fetch.return_value = {k: {"score": 80, "count": 1} for k in ["front", "back"]}
            tick()
            tick()
            self.assertEqual(len(comments), 1)
            tick()
            launch.assert_called_once()
            publisher.return_value = {"pr": 92}
            m.agent({"action": "create", "run": s["run"]})
            with self.assertRaises(ValueError):
                m.agent({"action": "ready", "run": s["run"]})
            m.agent(
                {
                    "action": "checkpoint",
                    "run": s["run"],
                    "offset": 0,
                    "head": sha,
                    "outcomes": ["test coverage A", "test coverage B"],
                }
            )
            self.assertEqual(s["phase"], "reviewing")
            publisher.return_value = {"ready": True}
            m.agent({"action": "ready", "run": s["run"], "head": sha})
            self.assertEqual(tick()["pr"], 92)
            m.control("/mutation/ack", {"run": s["run"]})
            self.assertTrue(tick()["idle"])
            self.assertEqual(s["phase"], "waiting")
            pr["merged"] = True
            tick()
            self.assertEqual(s["phase"], "complete")

    def test_publication_scope(self):
        state = {"mutation": True, "phase": "authoring", "run": 20261228}
        with self.assertRaises(ValueError):
            m.b.publish(
                state,
                {
                    "head": "a" * 40,
                    "title": "mutation updates",
                    "files": {"server/app/app.py": "forbidden"},
                    "action": "create",
                },
            )
