"""Check scheduler admission without GitHub writes."""

import sys
import unittest
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

sys.path.insert(
    0, str(Path(__file__).resolve().parents[3] / "charts/openhands/files/steward")
)
if TYPE_CHECKING:
    from charts.openhands.files.steward import release_bridge as bridge
else:
    import release_bridge as bridge


class ReleaseTest(unittest.TestCase):
    """Use in-memory substitutes for GitHub."""

    def test_removed_routes(self) -> None:
        """Reject every former repair route before any external request."""
        for path in ("/incident", "/tick", "/voice", "/accept", "/health", "/v1"):
            with self.assertRaises(ValueError):
                bridge.control(path, {})

    def test_retry_only_transient_publication(self) -> None:
        """Never retry a deployment, a veto, a stale attempt or an exhausted publication."""
        run: dict[str, object] = {
            "id": 88,
            "head_sha": "b" * 40,
            "head_branch": "main",
            "event": "workflow_dispatch",
            "status": "in_progress",
            "run_attempt": 1,
            "conclusion": None,
        }
        admitted = {"name": "Admission: admitted", "conclusion": "success"}
        failure: dict[str, object] = {
            "name": "lint",
            "conclusion": "failure",
            "run_attempt": 1,
        }
        jobs = [admitted, failure]
        with patch.object(bridge, "api") as api:
            api.return_value = {"workflow_runs": [run]}
            self.assertEqual(bridge.release_clock()["reason"], "active")
            api.assert_called_once()
            jobs.extend(
                [
                    {"name": "qg-verified", "conclusion": "success"},
                    {"name": "candidate", "conclusion": "success"},
                ]
            )
            failure["name"] = "publish"
            api.side_effect = [{"jobs": jobs, "total_count": 4}]
            if bridge.clock_control(run) is not None:
                self.fail("Unexpected control request")
            run.update(status="completed", conclusion="failure")
            api.side_effect = [{"jobs": jobs, "total_count": 4}]
            self.assertIsNone(bridge.clock_control(run))
            failure["steps"] = [
                {"name": "Transient registry failure", "conclusion": "failure"}
            ]
            for event in ("repository_dispatch", "workflow_dispatch"):
                api.side_effect = [
                    {"workflow_runs": [dict(run, event=event)]},
                    {"jobs": jobs, "total_count": 4},
                    {},
                ]
                self.assertEqual(bridge.release_clock()["reason"], "retry-publish")
                self.assertEqual(
                    api.call_args.args[1]["event_type"], "monori-release-control"
                )
            api.side_effect = [{"jobs": jobs, "total_count": 4}]
            if bridge.clock_control(dict(run, run_attempt=2)) is not None:
                self.fail("Unexpected control request")
            if bridge.clock_control(dict(run, run_attempt=3)) is not None:
                self.fail("Unexpected control request")
            if bridge.clock_control(dict(run, conclusion="cancelled")) is not None:
                self.fail("Unexpected control request")
            failure["name"] = "promote"
            api.side_effect = [{"jobs": jobs, "total_count": 4}]
            if bridge.clock_control(run) is not None:
                self.fail("Unexpected control request")

    def test_clock_never_reads_main_during_release(self) -> None:
        """A busy lock includes queued jobs and environment soak waits."""
        for status in (
            "queued",
            "requested",
            "waiting",
            "pending",
            "in_progress",
            "unknown",
        ):
            page = {"workflow_runs": [{"id": 88, "status": status}]}
            with patch.object(bridge, "api", return_value=page) as api:
                if bridge.control("/clock", {})["reason"] != "active":
                    self.fail(
                        'Expected bridge.control("/clock", {})["reason"] == "active"'
                    )
                api.assert_called_once()

    def test_clock_one_dispatch_for_next_sha(self) -> None:
        """Check duplicate delivery, cancellation and a competing dispatch."""
        sha = "b" * 40
        page = {
            "workflow_runs": [
                {"status": "completed", "head_sha": "a" * 40, "conclusion": "success"}
            ]
        }
        branch = {"protected": True, "commit": {"sha": sha}}
        clock = {"title": "Release dashboard", "state": "open", "body": "old"}
        with patch.object(bridge, "api") as api:
            api.side_effect = [
                page,
                branch,
                clock,
                {"workflow_runs": [{"status": "waiting"}]},
            ]
            if bridge.release_clock()["reason"] != "active-hotfix":
                self.fail(
                    'Expected bridge.release_clock()["reason"] == "active-hotfix"'
                )
            api.assert_called_with(
                "actions/workflows/hotfix.yml/runs?branch=main&per_page=100"
            )
            api.side_effect = [
                page,
                branch,
                clock,
                page,
                page,
                RuntimeError("rejected"),
            ]
            try:
                bridge.release_clock()
            except RuntimeError as error:
                if str(error) != "rejected":
                    raise
            else:
                self.fail("Expected dispatch rejection")
            api.assert_called_with(
                "dispatches", {"event_type": "monori-release"}, "POST"
            )
            api.reset_mock()
            api.side_effect = [page, branch, clock, page, page, {}, {}]
            if bridge.release_clock()["requested"] != sha:
                self.fail('Expected bridge.release_clock()["requested"] == sha')
            if api.call_args_list[-2].args != (
                "dispatches",
                {"event_type": "monori-release"},
                "POST",
            ):
                self.fail("Expected release dispatch before receipt")
            api.assert_called_with(
                "issues/853",
                {"body": f"Release dispatch accepted for main {sha}."},
                "PATCH",
            )
            api.side_effect = [
                page,
                branch,
                dict(clock, body=api.call_args.args[1]["body"]),
            ]
            if bridge.release_clock()["reason"] != "already-requested":
                self.fail(
                    'Expected bridge.release_clock()["reason"] == "already-requested"'
                )
            api.side_effect = [
                page,
                branch,
                clock,
                page,
                {"workflow_runs": [{"status": "queued"}]},
            ]
            if bridge.release_clock()["reason"] != "runs-changed":
                self.fail('Expected bridge.release_clock()["reason"] == "runs-changed"')
            api.side_effect = [
                {
                    "workflow_runs": [
                        {
                            "status": "completed",
                            "head_sha": sha,
                            "conclusion": "cancelled",
                        }
                    ]
                },
                branch,
            ]
            if bridge.release_clock()["reason"] != "already-attempted":
                self.fail(
                    'Expected bridge.release_clock()["reason"] == "already-attempted"'
                )
