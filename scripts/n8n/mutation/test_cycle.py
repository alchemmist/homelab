"""Offline lifecycle acceptance; never contact GitHub or invoke a real model."""

import sys
import time
import unittest
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, cast
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "charts/openhands/files/steward"))
if TYPE_CHECKING:
    from charts.openhands.files.steward import mutation_bridge as m
    from charts.openhands.files.steward import release_bridge as release
else:
    import mutation_bridge as m
    import release_bridge as release


def _api(
    sha: str,
    pr: dict[str, object],
    comments: list[dict[str, object]],
    path: str,
    body: dict[str, object] | None = None,
) -> object:
    if path == "git/ref/heads/main":
        return {"object": {"sha": sha}}
    if path.startswith("issues/851/comments?"):
        return comments
    if path == "issues/851/comments":
        comments.append(
            dict(
                cast("dict[str,object]", body),
                user={"login": "alchemmist"},
                issue_url="/monori/issues/851",
                id=901,
            )
        )
        return comments[-1]
    if path == "issues/comments/901":
        return comments[0]
    if path == "pulls/92":
        return pr
    if path == "issues/92/comments":
        return {}
    raise AssertionError(path)


RUN = 20261228
PULL = 92


class Cycle(unittest.TestCase):
    """Model the journal without external writes."""

    def _phase(self, state: dict[str, object], expected: str) -> None:
        if state["phase"] != expected:
            self.fail(f"Expected {expected}, got {state['phase']}")

    def test_multi_day(self) -> None:
        """Exercise the complete publication and acknowledgement sequence."""
        s: dict[str, object] = {"phase": "idle"}
        now = datetime(2026, 12, 27, 22, 0, tzinfo=UTC)
        sha = "a" * 40
        pr: dict[str, object] = {
            "number": 92,
            "head": {"ref": "mutation-851-20261228", "sha": sha},
            "base": {"ref": "main"},
            "state": "open",
            "merged": False,
            "draft": False,
        }
        comments: list[dict[str, object]] = []

        def tick() -> dict[str, object]:
            return m.control("/mutation/tick", {})

        with (
            patch.object(m, "journal", side_effect=s.copy),
            patch.object(m, "save", side_effect=s.update),
            patch.object(release, "api", side_effect=partial(_api, sha, pr, comments)),
            patch.object(m, "datetime") as clock,
            patch.object(m, "fetch") as fetch,
            patch.object(m, "launch", return_value="running") as launch,
            patch.object(release, "owned", return_value=pr),
            patch.object(release, "agent") as publisher,
        ):
            clock.now.return_value = now
            tick()
            self._phase(s, "sweep")
            clock.now.return_value = now.replace(day=29)
            fetch.side_effect = [None, {"time": time.time()}]
            tick()
            if s["run"] != RUN:
                self.fail("Unexpected s['run']")
            fetch.side_effect = None
            fetch.return_value = {k: {"score": 80, "count": 1} for k in ["front", "back"]}
            tick()
            tick()
            if len(comments) != 1:
                self.fail("Unexpected len(comments)")
            tick()
            launch.assert_called_once()
            publisher.return_value = {"pr": 92}
            m.agent({"action": "create", "run": s["run"]})
            try:
                m.agent({"action": "ready", "run": s["run"]})
            except ValueError:
                pass
            else:
                self.fail("Expected ValueError")
            m.agent(
                {
                    "action": "checkpoint",
                    "run": s["run"],
                    "offset": 0,
                    "head": sha,
                    "outcomes": ["test coverage A", "test coverage B"],
                }
            )
            self._phase(s, "reviewing")
            publisher.return_value = {"ready": True}
            m.agent({"action": "ready", "run": s["run"], "head": sha})
            if tick()["pr"] != PULL:
                self.fail("Unexpected tick()['pr']")
            m.control("/mutation/ack", {"run": s["run"]})
            if not tick()["idle"]:
                self.fail("Unexpected tick()['idle']")
            self._phase(s, "waiting")
            pr["merged"] = True
            tick()
            self._phase(s, "complete")

    def test_publication_scope(self) -> None:
        """Refuse publication outside test paths."""
        state = {"mutation": True, "phase": "authoring", "run": 20261228}
        try:
            release.publish(
                state,
                {
                    "head": "a" * 40,
                    "title": "mutation updates",
                    "files": {"server/app/app.py": "forbidden"},
                    "action": "create",
                },
            )
        except ValueError:
            pass
        else:
            self.fail("Expected ValueError")
