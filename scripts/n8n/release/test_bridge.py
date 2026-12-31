"""Exercise the two release stages with no GitHub writes, speech, messages or model calls."""

import sys
import unittest
from email.message import Message
from pathlib import Path
from typing import TYPE_CHECKING, cast
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "charts/openhands/files/steward"))
if TYPE_CHECKING:
    from charts.openhands.files.steward import publisher
    from charts.openhands.files.steward import release_bridge as bridge
else:
    import publisher
    import release_bridge as bridge


STAGES = 2
INCIDENT_RUN = 71


class ReleaseTest(unittest.TestCase):
    """Use in-memory substitutes for the durable production journal and Canvas."""

    def test_delivery(self) -> None:
        """Duplicate deliveries cannot start a second author or review session."""
        state: dict[str, object] = {"run": 17, "phase": "fix"}
        fix = state.copy()
        with (
            patch.object(bridge, "journal", side_effect=state.copy),
            patch.object(bridge, "save", side_effect=state.update),
            patch.object(bridge, "launch", return_value={}) as launch,
        ):
            if not bridge.control("/voice", fix)["announce"]:
                self.fail("Unexpected bridge.control('/voice', fix)['announce']")
            if bridge.control("/voice", fix)["announce"]:
                self.fail("Unexpected bridge.control('/voice', fix)['announce']")
            bridge.control("/accept", fix)
            try:
                bridge.control("/accept", fix)
            except ValueError:
                pass
            else:
                self.fail("Expected ValueError")
            if state["phase"] != "authoring":
                self.fail("Unexpected state['phase']")
            state.update(phase="review", pr=35)
            bridge.control("/accept", {"run": 17, "phase": "review"})
            if state.get("phase") != "reviewing":
                self.fail("Unexpected state['phase']")
            if launch.call_count != STAGES:
                self.fail("Unexpected launch.call_count")

    def test_session(self) -> None:
        """Check both bodies and the response-loss path without inference."""
        sessions: dict[str, dict[str, object]] = {}

        def canvas(path: str, body: dict[str, object] | None = None) -> dict[str, object]:
            if body:
                sessions["conversations/" + cast("str", body["conversation_id"])] = body
                return {}
            if path in sessions:
                return {"execution_status": "running"}
            raise HTTPError(path, 404, "", Message(), None)

        with (
            patch.object(bridge, "canvas", side_effect=canvas),
            patch.object(bridge, "profile", return_value="scoped"),
            patch.object(bridge, "evidence", return_value={}),
            patch.object(bridge, "owned", return_value={"number": 35}),
        ):
            for phase in ("fix", "fix", "review", "review"):
                bridge.launch({"run": 17, "phase": phase})
        if len(sessions) != STAGES:
            self.fail("Unexpected len(sessions)")
        if "/skill:ready-to-merge" not in cast(
            "str",
            bridge.rows(bridge.doc(list(sessions.values())[1]["initial_message"])["content"])[0][
                "text"
            ],
        ):
            self.fail("Unexpected '/skill:ready-to-merge'")

    def test_publisher_bounds(self) -> None:
        """Reject arbitrary operations and privileged file changes before publication."""
        with patch.object(bridge, "journal", return_value={"run": 17, "phase": "authoring"}):
            for action in ("merge", "ready", "create"):
                try:
                    bridge.agent(
                        {
                            "run": 17,
                            "action": action,
                            "head": "f" * 40,
                            "title": "test change",
                            "files": {".github/workflows/test.yml": "test"},
                        }
                    )
                except ValueError:
                    pass
                else:
                    self.fail("Expected ValueError")

    def test_release_paths(self) -> None:
        """Only release publication can add direct CI test modules."""
        files = {"ci/tests/test_render_pinned_cli.py": "pass"}
        try:
            publisher.changes(files, qa=True)
        except ValueError:
            pass
        else:
            self.fail("QA accepted a release test")
        if len(publisher.changes(files, release_tests=True)) != 1:
            self.fail("Expected one release test change")
        for path in (
            "ci/tests/conftest.py",
            "ci/tests/test_../x.py",
            "ci/tests/test_x.sh",
            "ci/tests/test_x.py/../x.py",
        ):
            try:
                publisher.changes({path: "pass"}, release_tests=True)
            except ValueError:
                pass
            else:
                self.fail(f"Release publication accepted {path}")

    def test_dotted_release_paths(self) -> None:
        """Keep dotted basenames scoped to release web changes."""
        path = "web/e2e/visibility.household.ts"
        publisher.changes({path: "test"}, qa=True, release_tests=True)
        try:
            publisher.changes({path: "test"}, qa=True)
        except publisher.InvalidChangePathError:
            pass
        else:
            self.fail("QA accepted a release-only path")
        for name in (
            "../bad.ts",
            ".hidden.ts",
            "foo..ts",
            "file.ts.yml",
            "lib./file.ts",
        ):
            try:
                publisher.changes({"web/e2e/" + name: "test"}, qa=True, release_tests=True)
            except publisher.InvalidChangePathError as error:
                if str(error) != "web/e2e/" + name:
                    self.fail("Incorrect path diagnostic")
            else:
                self.fail("Unsafe path accepted")

    def test_incident_only_for_failed_check_even_after_fast_cancel(self) -> None:
        """Never interpret an operator cancellation alone as a broken check."""
        run = {
            "id": INCIDENT_RUN,
            "status": "completed",
            "conclusion": "cancelled",
            "path": ".github/workflows/github-release.yml",
            "head_repository": {"full_name": publisher.REPO},
            "created_at": "2026-01-01T00:00:00Z",
            "head_sha": "a" * 40,
        }
        page = {"workflow_runs": [run]}
        with (
            patch.object(bridge, "journal", return_value={"resolved": 70}),
            patch.object(bridge, "api") as api,
            patch.object(bridge, "save") as save,
        ):
            for name, result in [
                ("Web coverage", "cancelled"),
                ("production-maintenance", "failure"),
            ]:
                api.side_effect = [
                    page,
                    {"total_count": 1, "jobs": [{"name": name, "conclusion": result}]},
                ]
                if not bridge.incident()["idle"]:
                    self.fail('Expected bridge.incident()["idle"]')
            save.assert_not_called()
            api.side_effect = [
                page,
                {
                    "total_count": 1,
                    "jobs": [{"name": "Web coverage", "conclusion": "failure"}],
                },
                [],
            ]
            if bridge.incident()["run"] != INCIDENT_RUN:
                self.fail('Expected bridge.incident()["run"] == INCIDENT_RUN')
            state = save.call_args.args[0]
            if state["phase"] != "fix":
                self.fail('Expected state["phase"] == "fix"')
            if not bridge.tick(state)["idle"]:
                self.fail('Expected bridge.tick(state)["idle"]')

    def test_second_page_advisory_failure(self) -> None:
        """A cancelled run can have its only failure after a full page."""
        failure = {"name": "Visual regression (advisory)", "conclusion": "failure"}
        with patch.object(bridge, "api") as api:
            api.side_effect = [
                {"total_count": 101, "jobs": [{"conclusion": "cancelled"}] * 100},
                {"total_count": 101, "jobs": [failure]},
            ]
            if bridge.incident_failures(INCIDENT_RUN) != [failure]:
                self.fail("Expected bridge.incident_failures(INCIDENT_RUN) == [failure]")
            if not api.call_args.args[0].endswith("&page=2"):
                self.fail('Expected api.call_args.args[0].endswith("&page=2")')

    def test_clock_dispatches_only_for_failed_checks_or_publication(self) -> None:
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
        failure = {"name": "lint", "conclusion": "failure", "run_attempt": 1}
        jobs = [admitted, failure]
        with patch.object(bridge, "api") as api:
            api.side_effect = [
                {"workflow_runs": [run]},
                {"jobs": jobs, "total_count": 2},
                {},
            ]
            if bridge.release_clock()["reason"] != "cancel":
                self.fail("Unexpected release control response")
            if api.call_args.args[1]["client_payload"]["run"] != run["id"]:
                self.fail("Unexpected release control response")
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
            api.side_effect = [
                {"workflow_runs": [run]},
                {"jobs": jobs, "total_count": 4},
                {},
            ]
            if bridge.release_clock()["reason"] != "retry-publish":
                self.fail("Unexpected release control response")
            if api.call_args.args[1]["event_type"] != "monori-release-control":
                self.fail("Unexpected release control response")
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
                    self.fail('Expected bridge.control("/clock", {})["reason"] == "active"')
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
                self.fail('Expected bridge.release_clock()["reason"] == "active-hotfix"')
            api.assert_called_with("actions/workflows/hotfix.yml/runs?branch=main&per_page=100")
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
            api.assert_called_with("dispatches", {"event_type": "monori-release"}, "POST")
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
                self.fail('Expected bridge.release_clock()["reason"] == "already-requested"')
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
                self.fail('Expected bridge.release_clock()["reason"] == "already-attempted"')

    def test_blocker_stops_retries(self) -> None:
        """Only a fixed outcome code reaches the journal or notification."""
        state = {"run": 17, "phase": "authoring", "started": "2026-01-01"}
        action = {
            "kind": "FinishAction",
            "message": "OUTCOME: path_rejected\nprivate text",
        }
        with (
            patch.object(bridge, "journal", return_value=state),
            patch.object(bridge, "api", return_value=[]) as api,
            patch.object(bridge, "launch") as launch,
            patch.object(bridge, "canvas") as canvas,
        ):
            canvas.side_effect = [
                {"execution_status": "finished"},
                {"items": [{"action": action}]},
            ] * 2
            alert = bridge.control("/tick", {})
            if alert["reason"] != "path_rejected" or alert["phase"] != "blocked":
                self.fail("Missing path rejection alert")
            body = api.call_args.args[1]["body"]
            if "private text" in body:
                self.fail("Private details escaped")
            api.side_effect = [[], [{"body": body, "user": {"login": "alchemmist"}}]]
            if not bridge.control("/tick", {})["idle"]:
                self.fail("Duplicate alert")
            launch.assert_not_called()

    def test_fallback_is_a_dedicated_single_model_profile(self) -> None:
        """Never reuse a broad personal profile for a provider retry."""
        name = "monori-release-v-deepseek-uc"
        agent = {"name": name, "llm_profile_ref": name, "id": "scoped"}
        model = {"name": name, "model": "openai/v-deepseek-uc"}
        with patch.object(bridge, "canvas") as canvas:
            details = dict(agent, tools=[{"name": "terminal"}, {"name": "file_editor"}])
            canvas.side_effect = [
                {"profiles": [agent]},
                {"profile": details},
                {"profiles": [model]},
            ]
            if bridge.profile(fallback=True) != "scoped":
                self.fail("Expected the scoped fallback profile")
            canvas.side_effect = [{"profiles": [dict(agent, llm_profile_ref="personal")]}]
            try:
                bridge.profile(fallback=True)
            except ValueError:
                pass
            else:
                self.fail("Fallback accepted a personal profile")

    def test_canvas_outages_preserve_all_three_repairs(self) -> None:
        """Three provider failures followed by two failed fixes still allow the third fix."""
        state = {"run": 17, "phase": "authoring"}
        event = {
            "kind": "ConversationErrorEvent",
            "code": "LLMServiceUnavailableError",
            "timestamp": "2020-01-01T00:00:00Z",
        }
        outage = [{"execution_status": "error"}, {"items": [event]}]
        fix = [{"execution_status": "finished"}, {"items": []}]
        with (
            patch.object(bridge, "api", return_value=[]),
            patch.object(bridge, "journal", return_value=state),
            patch.object(bridge, "launch") as launch,
            patch.object(bridge, "escalate") as escalate,
            patch.object(bridge, "canvas") as canvas,
        ):
            canvas.side_effect = outage * 3 + fix * 2 + [HTTPError("", 404, "", Message(), None)]
            bridge.recover(state)
            launch.assert_called_once_with({"run": 17, "phase": "fix"}, "fix-5", fallback=True)
            canvas.side_effect = outage * 4
            bridge.recover(state)
            escalate.assert_called_once_with(
                state, "fix", bridge.identity(17, "fix-3"), "infrastructure"
            )
            event["timestamp"] = "2099-01-01T00:00:00Z"
            canvas.side_effect = outage
            bridge.recover(state)
            launch.assert_called_once()
            escalate.assert_called_once()

    def test_terminal_retry(self) -> None:
        """Never retry a live agent or an author who already published."""
        state: dict[str, object] = {"run": 17, "phase": "authoring"}
        with (
            patch.object(bridge, "api", return_value=[]) as api,
            patch.object(bridge, "journal", return_value=state),
            patch.object(bridge, "launch") as launch,
            patch.object(bridge, "canvas") as canvas,
        ):
            canvas.side_effect = [
                {"execution_status": "finished"},
                {"items": []},
                HTTPError("", 404, "", Message(), None),
            ]
            bridge.recover(state)
            launch.assert_called_once_with({"run": 17, "phase": "fix"}, "fix-1", fallback=False)
            launch.reset_mock()
            canvas.side_effect = [
                {"execution_status": "running"},
            ]
            bridge.recover(state)
            api.return_value = [{"number": 35}]
            bridge.recover(state)
            launch.assert_not_called()

    def test_review_exhaustion(self) -> None:
        """Escalate exhausted draft reviews, never restart a ready PR."""
        state: dict[str, object] = {"run": 17, "phase": "reviewing", "pr": 35}
        with (
            patch.object(bridge, "api") as api,
            patch.object(bridge, "journal", return_value=state),
            patch.object(bridge, "canvas") as canvas,
        ):
            api.side_effect = [
                {"state": "open", "draft": False},
                {"state": "open", "draft": True},
                [],
                {},
            ]
            bridge.recover(state)
            canvas.assert_not_called()
            canvas.side_effect = [{"execution_status": "finished"}, {"items": []}] * 3
            bridge.recover(state)
            if api.call_args.args[0] != bridge.JOURNAL + "/comments":
                self.fail("Expected escalation in the release journal")

    def test_log_scope(self) -> None:
        """Only failed jobs of the validated incident are available, without credentials."""
        run = {
            "head_branch": "main",
            "head_repository": {"full_name": publisher.REPO},
            "path": ".github/workflows/quality-graph-train.yml",
            "head_sha": "b" * 40,
            "status": "completed",
        }
        jobs = {
            "total_count": 1,
            "jobs": [{"id": 22, "name": "coverage", "conclusion": "failure"}],
        }
        raw = (
            "env:\n  QG_BASE_SHA: "
            + "a" * 40
            + "\n  TEST: hidden\n##[endgroup]\nAuthorization: hidden\n"
            "https://example.org/?sig=hidden\nweb/src/app.ts: Missing lines 87\n"
        ).encode()
        with (
            patch.object(bridge, "api", side_effect=[run, jobs, run, jobs]),
            patch.object(bridge, "download", return_value=raw) as download,
        ):
            try:
                bridge.evidence(17, {"job": 23})
            except ValueError:
                pass
            else:
                self.fail("Accepted a job outside the run")
            download.assert_not_called()
            result = bridge.evidence(17, {"job": 22})
            if "hidden" in str(result):
                self.fail("Leaked sensitive log content")
            if bridge.doc(result["job"])["base_sha"] != "a" * 40:
                self.fail("Incorrect base SHA")
            if "Missing lines 87" not in str(result):
                self.fail("Missing coverage diagnostic")

    def test_foreign_report(self) -> None:
        """A job cannot nominate a report from another workflow run."""
        with (
            patch.object(bridge, "api", return_value={"workflow_run": {"id": 42}}),
            patch.object(bridge, "download") as download,
        ):
            try:
                bridge.annotations(
                    17,
                    "Artifact quality-result-color-1 successfully finalized. Artifact ID 89",
                )
            except ValueError:
                pass
            else:
                self.fail("Accepted a report from another run")
            download.assert_not_called()

    def test_actionable_failure(self) -> None:
        """Preserve the reason immediately before an exit code, not passing test titles."""
        raw = (
            "✓ failed test handled\n" * 50 + "web/src/x.ts: Missing lines 1,3\n"
            "Production rollout is not confirmed; reconcile before releasing\n"
            "##[error]Process completed with exit code 1."
        ).encode()
        job: dict[str, object] = {"id": 17}
        with patch.object(bridge, "download", return_value=raw):
            bridge.diagnostics(1, job)
        for reason in ("Missing lines 1,3", "Production rollout is not confirmed"):
            if reason not in str(job["errors"]):
                self.fail(f"Missing failure context: {reason}")
