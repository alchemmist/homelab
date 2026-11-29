"""Fixed-topic routing, immutable evidence and no automatic issue creation."""

import copy
import unittest
from unittest.mock import Mock

import pytest
import test_triage as f
from core import Failure
from integrations import GitHub
from managed_catalog import ManagedCatalog
from test_wait_integration import IntegrationTests

Doc = dict[str, object]


class PolicyTests(unittest.TestCase):
    """Managed-catalog policy validation and deterministic topic routing."""

    def test_bounded_unique_catalog_and_complete_historical_aliases(self) -> None:
        """The shipped policy stays bounded and every historical alias resolves."""
        p = ManagedCatalog()
        assert len(p.by_issue) == 20
        assert len(p.aliases) == 152
        assert p.route(f.event(), previous=164)["issue"] == 12
        assert p.route(f.event(), previous=54)["issue"] == 21

    def test_empty_overfull_and_duplicate_policies_fail_closed(self) -> None:
        """Empty, overfull, and duplicate-issue policies fail closed at construction."""
        with pytest.raises(Failure):
            ManagedCatalog({})
        p = copy.deepcopy(ManagedCatalog().policy)
        p["topics"]["bad"] = {"issue": 999, "members": [999], "title": "bad"}
        with pytest.raises(Failure):
            ManagedCatalog(p)
        p = copy.deepcopy(ManagedCatalog().policy)
        p["topics"]["review"]["issue"] = 12
        with pytest.raises(Failure):
            ManagedCatalog(p)

    def test_unknown_critical_incident_has_visible_review_bucket(self) -> None:
        """An unknown critical incident lands in the visible review bucket."""
        e = f.event()
        e["labels"] = {"alertname": "NewServiceFailure", "severity": "critical"}
        assert ManagedCatalog().route(e)["topic"] == "review"

    def test_pod_hash_changes_do_not_create_separate_workstreams(self) -> None:
        """Pod-suffix churn routes to one workstream instead of new issues."""
        p = ManagedCatalog()
        for pod in ("harbor-jobservice-abcd-123", "harbor-jobservice-xyzt-456"):
            e = f.event()
            e["labels"] = {
                "namespace": "harbor",
                "pod": pod,
                "alertname": "KubePodNotReady",
            }
            assert p.route(e)["issue"] == 25

    def test_no_post_issues_even_with_query_or_slash_and_before_reading_credentials(
        self,
    ) -> None:
        """A creation-disabled client rejects POST issues before any HTTP call."""
        http = Mock()
        g = GitHub(http, "nonexistent", allow_issue_creation=False)
        for path in ("/issues", "/issues/", "/issues?x=1"):
            with pytest.raises(Failure, match="AUTOMATIC_SPI_CREATION_DISABLED"):
                g.request("POST", path, {"title": "[SPI] not allowed"})
        http.request.assert_not_called()


class ManagedFlowTests(IntegrationTests):
    """Full engine runs against the managed catalog with a scripted GitHub."""

    def managed(self) -> None:
        """Install the catalog and a scripted issue/comment GitHub transport."""
        self.engine.catalog = ManagedCatalog()
        self.posts: list[tuple[str, object]] = []

        def request(method: str, path: str, body: object = None) -> Doc:
            if method == "GET":
                number = int(path.rsplit("/", 1)[-1])
                key = self.engine.catalog.by_issue[number]
                return {
                    "number": number,
                    "state": "open",
                    "title": "[SPI] managed fixture",
                    "body": "<!-- socrat-spi-catalog:v1:" + key + " -->",
                    "updated_at": "2026-11-10T00:00:00Z",
                }
            assert path.endswith("/comments")
            self.posts.append((path, body))
            return {
                "id": 444,
                "html_url": "https://github.com/alchemmist/homelab/issues/17#issuecomment-444",
            }

        self.github.request.side_effect = request

    def test_full_run_has_no_paid_match_or_catalog_scan_and_keeps_report_evidence(
        self,
    ) -> None:
        """A managed run skips paid match and catalog scans, publishing one comment."""
        self.managed()
        for stage in ("match", "collect", "analyze", "publish"):
            self.data = self.engine.run_v1(stage, self.data)
        assert self.data["outcome"] == "complete"
        self.model.match.assert_not_called()
        self.model.analyze.assert_called_once()
        self.github.snapshot.assert_not_called()
        self.github.open_signature.assert_not_called()
        assert len(self.posts) == 1
        assert self.posts[0][0] == "/issues/17/comments"
        assert "not proven root causes" in self.posts[0][1]["body"]
        assert "A service symptom requires investigation." in self.posts[0][1]["body"]
        assert self.store.get(self.key)["result"]["report"]["issue_number"] == 0
        assert self.store.get(self.key)["issue"] == 17
        assert self.store.get(self.key)["attempts"] == 1

    def test_closed_or_unmarked_anchor_stops_before_any_paid_analysis(self) -> None:
        """A closed or unmarked anchor issue stops before any paid analysis."""
        self.managed()
        self.github.request.side_effect = None
        for row in (
            {
                "number": 17,
                "state": "closed",
                "title": "[SPI] x",
                "body": "<!-- socrat-spi-catalog:v1:review -->",
            },
            {"number": 17, "state": "open", "title": "[SPI] x", "body": "wrong"},
        ):
            with self.subTest(row=row):
                self.github.request.return_value = row
                with pytest.raises(Failure, match="CATALOG_TARGET_UNAVAILABLE"):
                    self.engine.catalog.issue(
                        self.github, self.engine.catalog.route(f.event())
                    )
        self.model.match.assert_not_called()
        self.model.analyze.assert_not_called()

    def test_topic_comment_churn_does_not_repeat_paid_work(self) -> None:
        """Comment churn on publish never triggers a snapshot retry or re-analysis."""
        self.managed()
        for stage in ("match", "collect", "analyze"):
            self.data = self.engine.run_v1(stage, self.data)
        self.github.open_signature.side_effect = AssertionError(
            "No global snapshot retry allowed"
        )
        self.data = self.engine.run_v1("publish", self.data)
        assert self.data["status"] == "complete"
        self.model.analyze.assert_called_once()

    def test_ambiguous_comment_keeps_original_intent_without_new_issue(self) -> None:
        """An upstream comment failure keeps the original intent instead of a new issue."""
        self.managed()
        for stage in ("match", "collect", "analyze"):
            self.data = self.engine.run_v1(stage, self.data)
        original = self.github.request.side_effect

        def fail(method: str, path: str, body: object = None) -> Doc:
            if method == "POST":
                msg = "UPSTREAM_NETWORK_ERROR"
                raise Failure(msg)
            return original(method, path, body)

        self.github.request.side_effect = fail
        with pytest.raises(Failure):
            self.engine.run_v1("publish", self.data)
        assert "17" in self.store.get(self.key)["intent"]
        self.model.analyze.assert_called_once()

    def test_high_impact_probe_is_promoted_without_another_analysis_call(self) -> None:
        """A high-impact report promotes the route without another paid analysis."""
        self.managed()
        import json

        event = self.store.get(self.key)["event"]
        event["labels"] = {"alertname": "NewServiceFailure", "severity": "warning"}
        with self.store.db() as c:
            c.execute(
                "UPDATE jobs SET event=? WHERE id=?", (json.dumps(event), self.key)
            )
        report = f.report()
        report["severity"] = "high"
        self.model.analyze.return_value = report
        for stage in ("match", "collect", "analyze", "publish"):
            self.data = self.engine.run_v1(stage, self.data)
        row = self.store.get(self.key)
        assert row["result"]["catalog_original_route"]["issue"] == 50
        assert row["issue"] == 17
        self.model.analyze.assert_called_once()

    def test_s3_diagnostics_are_verified_before_comment_and_kept_private(self) -> None:
        """S3 evidence is verified before commenting and never leaks raw bytes."""
        import hashlib
        from unittest.mock import patch

        from evidence_bundle import prepare_bundle

        self.managed()
        bundle = prepare_bundle(
            f.event(),
            {},
            [{"name": "logs.json", "content": "private diagnostic bytes"}],
        )
        self.evidence.collect.return_value = {"bundle": bundle}
        self.engine.storage_backend = "s3"
        self.engine.storage = Mock()

        def verify(key: object, raw: object) -> Doc:
            assert len(self.posts) == 0
            return {
                "bucket": "spi-evidence",
                "key": key,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "size": len(raw),
                "verified": True,
            }

        self.engine.storage.ensure_object.side_effect = verify
        with patch.dict(
            "os.environ",
            {"SPI_EVIDENCE_PUBLIC_ORIGIN": "https://rustfs.socrat.alchemmist.xyz"},
        ):
            for stage in ("match", "collect", "analyze", "publish"):
                self.data = self.engine.run_v1(stage, self.data)
        body = self.posts[0][1]["body"]
        assert "https://rustfs.socrat.alchemmist.xyz/spi/v1/" in body
        assert "private diagnostic bytes" not in body
        assert self.engine.storage.ensure_object.call_count >= 2
        self.model.analyze.assert_called_once()


class ProductionContractTests(unittest.TestCase):
    """Static guarantees over the production service wiring."""

    def test_every_production_github_client_blocks_new_issue_creation(self) -> None:
        """Every GitHub client built in serve() disables automatic issue creation."""
        import ast
        import inspect

        import service

        tree = ast.parse(inspect.getsource(service.serve))
        clients = [
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Name)
            and n.func.id == "GitHub"
        ]
        assert len(clients) >= 2
        for node in clients:
            flags = [k.value for k in node.keywords if k.arg == "allow_issue_creation"]
            assert len(flags) == 1
            assert ast.literal_eval(flags[0]) is False


class ResolutionAliasTests(unittest.TestCase):
    """Alias resolution after the original episode completed."""

    setUp = f.CoreTests.setUp
    tearDown = f.CoreTests.tearDown

    def test_resolved_episode_follows_alias_without_rewriting_old_job(self) -> None:
        """A resolved episode routes via the alias without rewriting the old job."""
        from service import Engine

        old = self.store.enqueue(f.event())["job_id"]
        self.store.claim()
        self.store.save(old, 4, {}, state="complete", issue=54)
        key = self.store.enqueue(f.event("resolved"))["job_id"]
        github = Mock()
        model = Mock()
        evidence = Mock()
        evidence.collect.return_value = {}
        posts = []

        def request(method: str, path: str, body: object = None) -> Doc:
            if method == "GET":
                assert path == "/issues/21"
                return {
                    "number": 21,
                    "state": "open",
                    "title": "[SPI] LMS",
                    "body": "<!-- socrat-spi-catalog:v1:lms -->",
                }
            assert path == "/issues/21/comments"
            posts.append(body)
            return {"id": 555}

        github.request.side_effect = request
        engine = Engine(
            self.store, github, model, evidence, write=True, catalog=ManagedCatalog()
        )
        data = engine.claim({"execution_id": "1001", "workflow_revision": "durable-v1"})
        assert data["job_id"] == key
        for stage in ("match", "collect", "analyze", "publish"):
            data = engine.run_v1(stage, data)
        assert data["status"] == "complete"
        assert self.store.get(old)["issue"] == 54
        assert self.store.get(key)["issue"] == 21
        assert len(posts) == 1
        assert "does not establish root-cause remediation" in posts[0]["body"]
        model.match.assert_not_called()
        model.analyze.assert_not_called()
