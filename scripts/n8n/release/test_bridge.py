"""Exercise the two release stages with no GitHub writes, speech, messages or model calls."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(
    0, str(Path(__file__).resolve().parents[3] / "charts/openhands/files/steward")
)
import release_bridge as bridge


class ReleaseTest(unittest.TestCase):
    """Use in-memory substitutes for the durable production journal and Canvas."""

    def test_delivery(self):
        """Duplicate deliveries cannot start a second author or review session."""
        state = {"run": 17, "phase": "fix"}
        fix = state.copy()
        with (
            patch.object(bridge, "journal", side_effect=lambda: state.copy()),
            patch.object(bridge, "save", side_effect=state.update),
            patch.object(bridge, "launch", return_value={}) as launch,
        ):
            self.assertTrue(bridge.control("/voice", fix)["announce"])
            self.assertFalse(bridge.control("/voice", fix)["announce"])
            bridge.control("/accept", fix)
            with self.assertRaises(ValueError):
                bridge.control("/accept", fix)
            self.assertEqual(state["phase"], "authoring")
            state.update(phase="review", pr=35)
            bridge.control("/accept", {"run": 17, "phase": "review"})
            self.assertEqual(state["phase"], "reviewing")
            self.assertEqual(launch.call_count, 2)

    def test_session(self):
        """Check both bodies and the response-loss path without inference."""
        sessions = {}

        def canvas(path, body=None):
            if body:
                sessions["conversations/" + body["conversation_id"]] = body
                return {}
            if path in sessions:
                return {"execution_status": "running"}
            raise HTTPError(path, 404, "", None, None)

        with (
            patch.object(bridge, "canvas", side_effect=canvas),
            patch.object(bridge, "profile", return_value="scoped"),
            patch.object(bridge, "evidence", return_value={}),
            patch.object(bridge, "owned", return_value={"number": 35}),
        ):
            for phase in ("fix", "fix", "review", "review"):
                bridge.launch({"run": 17, "phase": phase})
        self.assertEqual(len(sessions), 2)
        self.assertIn(
            "/skill:ready-to-merge",
            list(sessions.values())[1]["initial_message"]["content"][0]["text"],
        )

    def test_publisher_bounds(self):
        """Reject arbitrary operations and privileged file changes before publication."""
        with patch.object(
            bridge, "journal", return_value={"run": 17, "phase": "authoring"}
        ):
            for action in ("merge", "ready", "create"):
                with self.assertRaises(ValueError):
                    bridge.agent(
                        {
                            "run": 17,
                            "action": action,
                            "head": "f" * 40,
                            "title": "test change",
                            "files": {".github/workflows/test.yml": "test"},
                        }
                    )
