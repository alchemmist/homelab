"""Contract tests for the triage core, adapters and stage machine.

Fixture constants: a redelivered alert records exactly two deliveries;
matching one page-batched model call per ten issues spans three calls;
the paginated open-issue snapshot keeps 21 real issues minus the PR;
the metric fixture peaks at a sample value of seven; and the fixture
issue the engines write to is number seven.
"""

import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import cast, override
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
import pytest
from core import REPORT_SCHEMA, Failure, Store, clean, digest, normalize, render, validate
from integrations import Evidence, GitHub, Model, metric_summary
from service import Engine

ROOT = Path(__file__).resolve().parents[2]

SECOND_DELIVERY_COUNT = 2
MODEL_MATCH_BATCH_CALLS = 3
OPEN_SPI_ISSUES_WITH_PR = 21
SERIES_PEAK_VALUE = 7
FIXTURE_ISSUE_NUMBER = 7


def event(status: str = "firing", start: str = "2026-11-03T13:00:00Z") -> dict[str, object]:
    """Build a normalized Alertmanager event for the given status and start time."""
    return normalize(
        {
            "source": "test",
            "alert": {
                "status": status,
                "startsAt": start,
                "endsAt": "2026-11-03T13:01:00Z" if status == "resolved" else "",
                "fingerprint": "abc",
                "labels": {"alertname": "TestAlert", "namespace": "test"},
                "annotations": {"summary": "Test alert"},
            },
        }
    )


def report(number: int = 0) -> dict[str, object]:
    """Build a schema-valid analysis report referring to the given issue number."""
    return {
        "title": "[SPI] Test service interruption",
        "summary": "A service symptom requires investigation.",
        "severity": "unknown",
        "confidence": "low",
        "issue_number": number,
        "match_reason": "No established shared root cause.",
        "impact": "User impact has not been established.",
        "facts": ["An alert fired."],
        "hypotheses": ["A transient dependency failure is possible."],
        "alert_quality": "insufficient_evidence",
        "alert_assessment": "Recovery alone does not prove a false positive.",
        "service_actions": ["Inspect the dependency."],
        "monitoring_actions": ["Measure duration before changing the threshold."],
        "missing_evidence": ["Request success metrics."],
    }


class CoreTests(unittest.TestCase):
    """End-to-end checks for the store, normalizer, redaction and rendering core."""

    @override
    def setUp(self) -> None:
        """Create a throwaway SQLite store."""
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "jobs.sqlite")

    @override
    def tearDown(self) -> None:
        """Remove the throwaway store."""
        self.tmp.cleanup()

    def test_duplicate_delivery_is_not_new_job(self) -> None:
        """Same delivery twice records one job with two deliveries."""
        assert not self.store.enqueue(event())["duplicate"]
        assert self.store.enqueue(event())["duplicate"]
        key = cast("str", event()["event_key"])
        assert self.store.get(key)["deliveries"] == SECOND_DELIVERY_COUNT

    def test_new_episode_and_resolve_are_distinct(self) -> None:
        """Distinct starts make distinct episodes; resolves keep the episode."""
        assert event()["event_key"] != event("resolved")["event_key"]
        assert event()["episode"] != event(start="2026-11-03T14:00:00Z")["episode"]
        assert event()["episode"] == event("resolved")["episode"]

    def test_claim_is_exclusive_and_survives_restart(self) -> None:
        """Only one claim wins even across a reopened store."""
        self.store.enqueue(event())
        first = self.store.claim()
        path_slot = "path"
        second = Store(getattr(self.store, path_slot)).claim()
        assert first["job_id"]
        assert not second["job_id"]

    def test_expired_lease_is_recovered(self) -> None:
        """A zeroed lease lets the job be claimed again."""
        self.store.enqueue(event())
        first = self.store.claim()
        with self.store.db() as c:
            c.execute("UPDATE jobs SET lease=0")
        assert first == self.store.claim()

    def test_process_restart_releases_claim_but_preserves_progress(self) -> None:
        """Restart frees the claim but keeps saved stage progress."""
        self.store.enqueue(event())
        key = cast("str", self.store.claim()["job_id"])
        self.store.save(key, 1, {"match": {"candidates": []}})
        path_slot = "path"
        restored = Store(getattr(self.store, path_slot))
        assert restored.recover_on_start() == 1
        assert restored.claim()["job_id"] == key
        assert restored.get(key)["stage"] == 1

    def test_group_insert_rolls_back_atomically(self) -> None:
        """A bad row aborts the whole batch insert."""
        first = event()
        second = event(start="2026-11-03T14:00:00Z")
        second.pop("episode")
        with pytest.raises(KeyError):
            self.store.enqueue_many([first, second])
        assert self.store.health()["counts"] == {}

    def test_invalid_annotations_rejected_before_storage(self) -> None:
        """Malformed annotations fail normalization before storage."""
        with pytest.raises(Failure):
            normalize(
                {
                    "alert": {
                        "status": "firing",
                        "startsAt": "2026-11-03T13:00:00Z",
                        "labels": {"alertname": "Test"},
                        "annotations": [],
                    }
                }
            )

    def test_bad_timestamp_is_rejected(self) -> None:
        """A malformed start time is rejected by normalization."""
        with pytest.raises(Failure):
            event(start="not a time")

    def test_redaction_precedes_model(self) -> None:
        """Secrets are redacted before anything reaches the model."""
        secret = "ghp_" + "x" * 25
        assert secret not in json.dumps(
            clean({"password": "private", "message": secret, "description": "token=private"})
        )
        cleaned = cast("dict[str, object]", clean({"Authorization": "Bearer xyz"}))
        assert cleaned["Authorization"] == "[REDACTED]"

    def test_english_contract(self) -> None:
        """Non-English prose is rejected by rendering."""
        r = report()
        r["summary"] = "Ошибка сервиса"
        with pytest.raises(Failure, match="NON_ENGLISH"):
            render(r, event())

    def test_strict_schema_and_boolean_target(self) -> None:
        """Schema violations and boolean issue numbers are rejected."""
        r = report()
        r["issue_number"] = True
        with pytest.raises(Failure):
            validate(r, REPORT_SCHEMA)
        r = report()
        r["unexpected"] = "x"
        with pytest.raises(Failure):
            validate(r, REPORT_SCHEMA)

    def test_publication_marker_and_prefix(self) -> None:
        """Rendered output carries the SPI marker and title prefix."""
        r = report()
        r["title"] = "Service issue"
        title, body = render(r, event())
        assert title.startswith("[SPI] ")
        assert cast("str", event()["event_key"]) in body
        assert "## Alert quality" in body

    def test_reject_model_secret(self) -> None:
        """A secret echoed by the model is refused."""
        r = report()
        r["summary"] = "Authorization: Bearer ghp_" + "x" * 25
        with pytest.raises(Failure):
            render(r, event())


class AdapterTests(unittest.TestCase):
    """Check GitHub pagination and model batching behaviour of the adapters."""

    def test_github_paginates_all_open_and_excludes_pr(self) -> None:
        """Candidate lookup walks every page and drops pull requests."""
        http = Mock()
        http.request.side_effect = [
            [
                {"number": i, "title": "[SPI] Test", "state": "open", "updated_at": "first"}
                for i in range(1, 21)
            ],
            [
                {"number": 101, "title": "[SPI] Last", "updated_at": "first"},
                {"number": 102, "title": "[SPI] PR", "pull_request": {}},
            ],
        ]
        with tempfile.NamedTemporaryFile(mode="w") as f:
            f.write("fake-token")
            f.flush()
            items = GitHub(http, f.name).issues()
        assert len(items) == OPEN_SPI_ISSUES_WITH_PR
        assert "state=open" in http.request.call_args_list[0].args[1]
        assert "page=2" in http.request.call_args_list[1].args[1]

    def test_model_matches_every_batch(self) -> None:
        """Matching iterates through all candidate batches."""
        model = Model(Mock(), "fake")
        call = Mock(return_value={"issue_number": 0, "reason": "Different", "confidence": "low"})
        object.__setattr__(model, "call", call)
        issues = [{"number": i} for i in range(25)]
        r = model.match(event(), issues)
        assert call.call_count == MODEL_MATCH_BATCH_CALLS
        assert r["reviewed_numbers"] == list(range(25))

    def test_invented_issue_is_rejected(self) -> None:
        """A candidate number outside the snapshot is rejected."""
        model = Model(Mock(), "fake")
        call = Mock(return_value={"issue_number": 999, "reason": "Same", "confidence": "high"})
        object.__setattr__(model, "call", call)
        with pytest.raises(Failure, match="INVALID_MATCH_TARGET"):
            model.match(event(), [{"number": 1}])

    def test_schema_retry_is_bounded(self) -> None:
        """Repeated schema failures stop after a bounded retry."""
        http = Mock()
        http.request.return_value = {"choices": [{"message": {"content": "not json"}}]}
        model = Model(http, "fake", min_interval=0, store=Mock())
        with pytest.raises(Failure):
            model.match(event(), [])
        assert http.request.call_count == 1


class EvidenceTests(unittest.TestCase):
    """Check evidence collection limits and metric fidelity of the HTTP adapters."""

    def test_metric_summary_preserves_transient_peak_and_empty_data(self) -> None:
        """Peaks survive downsampling and empty windows stay empty."""
        data = {
            "data": {
                "resultType": "matrix",
                "result": [
                    {"metric": {"name": "example"}, "values": [[1, "0"], [2, "7"], [3, "0"]]}
                ],
            }
        }
        result = metric_summary(data)
        series = cast("list[dict[str, object]]", cast("dict[str, object]", result)["series"])
        assert series[0]["maximum"] == SERIES_PEAK_VALUE
        last = cast("dict[str, object]", series[0]["last"])
        assert last["value"] == 0
        assert "values" not in series[0]
        limitation = cast("dict[str, object]", result)["limitation"]
        assert "do not establish" in cast("str", limitation)

    def test_http_200_observability_error_is_not_evidence(self) -> None:
        """A 200 carrying an error body is discarded, not stored."""
        http = Mock()
        http.request.return_value = {"status": "error", "error": "not secret"}
        with pytest.raises(Failure, match="OBSERVABILITY_QUERY_ERROR"):
            Evidence(http, "fake", "http://grafana").get("/api/test")

    def test_host_profile_and_no_raw_trace_attributes(self) -> None:
        """Host profiles drop raw trace attributes from evidence."""
        http = Mock()

        def request(_method: str, url: str, *_args: object, **_kwargs: object) -> dict[str, object]:
            if "/api/v1/query?" in url:
                return {"data": {"result": [{"metric": {"nodename": "socrat-0"}}]}}
            if "/api/traces/" in url:
                return {
                    "resourceSpans": [
                        {
                            "scopeSpans": [
                                {
                                    "spans": [
                                        {
                                            "status": {"code": 2},
                                            "attributes": [
                                                {"key": "password", "value": "do-not-publish"}
                                            ],
                                        }
                                    ]
                                }
                            ]
                        }
                    ]
                }
            return {"data": {}}

        http.request.side_effect = request
        e = event()
        labels = cast("dict[str, object]", e["labels"])
        labels.update(instance="test:9100", name="example.service", trace_id="a" * 32)
        data = Evidence(http, "fake", "http://grafana").collect(e)
        queries = cast("list[dict[str, object]]", cast("dict[str, object]", data)["queries"])
        sources = [q["source"] for q in queries]
        assert "node_identity" in sources
        assert "host_log_error_frequency" in sources
        assert "tempo_trace_summary" in sources
        assert "do-not-publish" not in json.dumps(data)
        assert "attributes" not in json.dumps(queries)

    def test_repository_reference_is_not_deployed_proof(self) -> None:
        """A repo link never proves a running version."""
        http = Mock()
        http.request.return_value = {
            "encoding": "base64",
            "content": base64.b64encode(b"# Safe runbook").decode(),
            "sha": "abc",
            "size": 14,
        }
        with tempfile.NamedTemporaryFile(mode="w") as f:
            f.write("fake")
            f.flush()
            g = GitHub(http, f.name)
            assert g.source_reference("https://evil.example/secret") is None
            reference = g.source_reference(
                "https://github.com/alchemmist/homelab/blob/main/docs/n8n/spi/setup.md"
            )
            match_target = cast("dict[str, object]", reference)
        assert not match_target["deployed_version_verified"]
        assert match_target["ref"] == "main"


class EngineTests(unittest.TestCase):
    """Drive the stage machine through dry-run, write, reconcile and restart cases."""

    @override
    def setUp(self) -> None:
        """Build a mock-backed engine with writes disabled."""
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "db")
        self.github = Mock()
        self.github.snapshot.return_value = []
        self.github.open_signature.side_effect = lambda: digest(
            [(x["number"], x["updated_at"]) for x in self.github.snapshot.return_value]
        )
        self.model = Mock()
        self.model.match.return_value = {"candidates": []}
        self.model.analyze.return_value = report()
        self.evidence = Mock()
        self.evidence.collect.return_value = {"missing": ["logs"]}
        self.engine = Engine(self.store, self.github, self.model, self.evidence, write=False)

    @override
    def tearDown(self) -> None:
        """Remove the throwaway store."""
        self.tmp.cleanup()

    def process(self, e: dict[str, object] | None = None, through: int = 4) -> str:
        """Advance the requested engine stages and return the job key."""
        key = cast("str", self.store.enqueue(e or event())["job_id"])
        self.store.claim()
        for stage in ["match", "collect", "analyze", "publish"][:through]:
            self.engine.run(stage, key)
        return key

    def test_dry_run_never_writes(self) -> None:
        """Dry-run completes stages without touching GitHub."""
        key = self.process()
        assert self.store.get(key)["state"] == "dry_run"
        self.github.request.assert_not_called()

    def test_new_issue(self) -> None:
        """A novel episode opens one issue."""
        self.engine.write = True
        self.github.request.return_value = {"number": 7}
        key = self.process()
        assert self.store.get(key)["issue"] == FIXTURE_ISSUE_NUMBER
        assert self.github.request.call_args.args[1] == "/issues"

    def test_existing_issue_adds_comment(self) -> None:
        """A matched episode comments on the open issue."""
        self.engine.write = True
        self.model.match.return_value = {"candidates": [{"number": 7}]}
        self.model.analyze.return_value = report(7)
        self.process()
        assert self.github.request.call_args.args[1] == "/issues/7/comments"

    def test_ambiguous_write_is_reconciled_not_repeated(self) -> None:
        """A lost write response is reconciled instead of re-issued."""
        self.engine.write = True
        key = self.process(through=3)
        self.github.request.side_effect = Failure("UPSTREAM_NETWORK_ERROR")
        with pytest.raises(Failure):
            self.engine.run("publish", key)
        self.github.reconcile.return_value = 7
        with self.store.db() as c:
            c.execute("UPDATE jobs SET available=0,lease=0")
        self.store.claim()
        self.engine.run("publish", key)
        assert self.github.request.call_count == 1
        assert self.store.get(key)["issue"] == FIXTURE_ISSUE_NUMBER

    def test_unreconciled_write_requires_review(self) -> None:
        """An unreconciled ambiguous write defers for review."""
        self.engine.write = True
        key = self.process(through=3)
        self.github.request.side_effect = Failure("HTTP_500")
        with pytest.raises(Failure):
            self.engine.run("publish", key)
        self.github.reconcile.return_value = 0
        with self.store.db() as c:
            c.execute("UPDATE jobs SET available=0,lease=0")
        self.store.claim()
        with pytest.raises(Failure, match="WRITE_NEEDS_REVIEW"):
            self.engine.run("publish", key)
        assert self.store.get(key)["state"] == "dead"
        assert self.github.request.call_count == 1

    def test_changed_open_issues_restarts_matching(self) -> None:
        """Open-issue drift invalidates saved match progress."""
        self.engine.write = True
        key = self.process(through=3)
        self.github.snapshot.return_value = [{"number": 3, "updated_at": "later"}]
        with pytest.raises(Failure, match="OPEN_SPI_CHANGED"):
            self.engine.run("publish", key)
        assert self.store.get(key)["stage"] == 0
        self.github.request.assert_not_called()

    def test_resolved_does_not_create_issue(self) -> None:
        """A resolved event with no match opens nothing."""
        self.engine.write = True
        self.process(event("resolved"))
        self.github.request.assert_not_called()
        self.model.match.assert_not_called()

    def test_resolved_comments_but_does_not_close(self) -> None:
        """A resolved event comments but never closes the issue."""
        self.engine.write = True
        self.github.request.return_value = {"number": 7}
        self.process()
        self.github.reset_mock()
        self.github.request.return_value = {"state": "open"}
        self.process(event("resolved"))
        assert self.github.request.call_args.args[0:2] == ("POST", "/issues/7/comments")
        assert "state" not in self.github.request.call_args.args[2]

    def test_closed_issue_not_reopened_on_resolution(self) -> None:
        """Resolution never reopens an already-closed issue."""
        self.engine.write = True
        self.github.request.return_value = {"number": 7}
        self.process()
        self.github.reset_mock()
        self.github.request.return_value = {"state": "closed"}
        self.process(event("resolved"))
        assert self.github.request.call_count == 1

    def test_saved_stages_are_idempotent(self) -> None:
        """Replaying saved stages performs no duplicate writes."""
        key = self.process(through=2)
        self.engine.run("match", key)
        self.engine.run("collect", key)
        assert self.model.match.call_count == 1
        assert self.evidence.collect.call_count == 1


if __name__ == "__main__":
    unittest.main()
