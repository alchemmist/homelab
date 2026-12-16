"""Fixed-topic routing, immutable evidence and no automatic issue creation.

Catalog bounds pinned here: the shipped managed-catalog policy stays
bounded with CATALOG_ISSUE_COUNT issues; every historical alias, old and
new, resolves through the shipped policy (HISTORICAL_ALIAS_COUNT); pod
-suffix churn lands on the single pinned harbor workstream issue
(HARBOR_POD_STREAM_ISSUE); the visible review bucket anchors under
REVIEW_ANCHOR_ISSUE; a promoted high-impact probe departs from
HIGH_IMPACT_PROMOTED_FROM; S3 evidence is integrity-verified over at
least EVIDENCE_VERIFY_MIN_CALLS objects; every production GitHub client
is checked by the serve() contract (GITHUB_CLIENT_MIN_COUNT); alias
resolution pairs the completed RESOLVED_LMS_ISSUE episode with its
aliased ALIASED_LMS_ISSUE follow-up.
"""

import ast
import copy
import hashlib
import inspect
import json
import unittest
from typing import TYPE_CHECKING, Protocol, cast
from unittest.mock import Mock, patch

import pytest
import test_triage as f
from test_wait_integration import IntegrationTests

if TYPE_CHECKING:
    from services.spi.backend.core import MAX_FAILURES, Failure, Store
else:
    from core import MAX_FAILURES, Failure, Store
if TYPE_CHECKING:
    from services.spi.backend.evidence_bundle import prepare_bundle
else:
    from evidence_bundle import prepare_bundle
if TYPE_CHECKING:
    from services.spi.backend.integrations import GitHub
else:
    from integrations import GitHub
if TYPE_CHECKING:
    from services.spi.backend.managed_catalog import ManagedCatalog
else:
    from managed_catalog import ManagedCatalog
if TYPE_CHECKING:
    from services.spi.backend.service import Engine, log_event, serve
else:
    from service import Engine, log_event, serve
Doc = dict[str, object]

ANALYZED_STAGE = 3
CATALOG_ISSUE_COUNT = 20
HISTORICAL_ALIAS_COUNT = 152
ROUTE_FRESH_REVIEW_ISSUE = 12
ROUTE_RESOLVED_HISTORY_ISSUE = 21
HARBOR_POD_STREAM_ISSUE = 25
REVIEW_ANCHOR_ISSUE = 17
HIGH_IMPACT_PROMOTED_FROM = 50
EVIDENCE_VERIFY_MIN_CALLS = 2
GITHUB_CLIENT_MIN_COUNT = 2
RESOLVED_LMS_ISSUE = 54
ALIASED_LMS_ISSUE = 21


class Catalog(Protocol):
    """The managed-catalog slots the managed flow reads through."""

    by_issue: dict[int, str]

    def route(self, event: Doc, previous: int = 0) -> Doc:
        """Route one event to its managed issue."""
        ...

    def issue(self, github: Mock, route: Doc) -> Doc:
        """Resolve the managed target issue for one route."""
        ...


class CreationDisabledApi(Protocol):
    """A GitHub client that may be built with creation disabled."""

    def __call__(self, http: object, token: object, *, allow_issue_creation: bool) -> GitHub:
        """Build the client."""
        ...


class CatalogEngineFactory(Protocol):
    """An engine factory accepting a managed catalog."""

    def __call__(self, *args: object, **kwargs: object) -> Engine:
        """Build the engine from the fixture constructor arguments."""
        ...


class ManagedEngine(Protocol):
    """The engine slots the managed flow installs beyond the base fixture."""

    catalog: Catalog
    storage_backend: str
    storage: Mock

    def run_v1(self, stage: str, data: Doc) -> Doc:
        """Run one pipeline stage."""
        ...


def rotated_catalog() -> ManagedCatalog:
    """Simulate a reviewed change of the active review anchor, retaining its alias."""
    policy = ManagedCatalog().policy
    review = cast("dict[str, Doc]", policy["topics"])["review"]
    review.update(issue=999, members=[17, 999])
    return ManagedCatalog(policy)


class PolicyTests(unittest.TestCase):
    """Managed-catalog policy validation and deterministic topic routing."""

    def test_bounded_unique_catalog_and_complete_historical_aliases(self) -> None:
        """The shipped policy stays bounded and every historical alias resolves."""
        p = ManagedCatalog()
        assert len(p.by_issue) == CATALOG_ISSUE_COUNT
        assert len(p.aliases) == HISTORICAL_ALIAS_COUNT
        assert p.route(f.event(), previous=164)["issue"] == ROUTE_FRESH_REVIEW_ISSUE
        assert p.route(f.event(), previous=54)["issue"] == ROUTE_RESOLVED_HISTORY_ISSUE

    def test_empty_overfull_and_duplicate_policies_fail_closed(self) -> None:
        """Empty, overfull, and duplicate-issue policies fail closed at construction."""
        with pytest.raises(Failure):
            ManagedCatalog({})
        p = copy.deepcopy(ManagedCatalog().policy)
        bad_topic = {"issue": 999, "members": [999], "title": "bad"}
        cast("dict[str, object]", p["topics"])["bad"] = bad_topic
        with pytest.raises(Failure):
            ManagedCatalog(p)
        p = copy.deepcopy(ManagedCatalog().policy)
        cast("dict[str, object]", cast("dict[str, object]", p["topics"])["review"])["issue"] = 12
        with pytest.raises(Failure):
            ManagedCatalog(p)

    def test_malformed_json_objects_report_catalog_failure(self) -> None:
        """Malformed document, topic map and individual topic all use the policy error."""
        policy = ManagedCatalog().policy
        topics = cast("dict[str, object]", policy["topics"])
        invalid_documents: tuple[object, ...] = (
            [],
            {**policy, "topics": []},
            {**policy, "topics": {**topics, "review": []}},
        )
        for invalid in invalid_documents:
            with (
                self.subTest(invalid=invalid),
                pytest.raises(Failure, match="INVALID_CATALOG_POLICY"),
            ):
                ManagedCatalog(invalid)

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
            assert p.route(e)["issue"] == HARBOR_POD_STREAM_ISSUE

    def test_no_post_issues_even_with_query_or_slash_and_before_reading_credentials(
        self,
    ) -> None:
        """A creation-disabled client rejects POST issues before any HTTP call."""
        http = Mock()
        creation_disabled = cast("CreationDisabledApi", GitHub)
        g = creation_disabled(http, "nonexistent", allow_issue_creation=False)
        for path in ("/issues", "/issues/", "/issues?x=1"):
            with pytest.raises(Failure, match="AUTOMATIC_SPI_CREATION_DISABLED"):
                g.request("POST", path, {"title": "[SPI] not allowed"})
        http.request.assert_not_called()


class ManagedFlowTests(IntegrationTests):
    """Full engine runs against the managed catalog with a scripted GitHub."""

    def managed(self) -> None:
        """Install the catalog and a scripted issue/comment GitHub transport."""
        engine = cast("ManagedEngine", self.engine)
        engine.catalog = ManagedCatalog()
        self.posts: list[tuple[str, Doc]] = []

        def request(method: str, path: str, body: object = None) -> Doc:
            if method == "GET":
                number = int(path.rsplit("/", 1)[-1])
                key = engine.catalog.by_issue[number]
                return {
                    "number": number,
                    "state": "open",
                    "comments": 0,
                    "title": "[SPI] managed fixture",
                    "body": "<!-- socrat-spi-catalog:v1:" + key + " -->",
                    "updated_at": "2026-11-10T00:00:00Z",
                }
            assert path.endswith("/comments")
            self.posts.append((path, cast("Doc", body)))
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
        assert "not proven root causes" in cast("str", self.posts[0][1]["body"])
        assert "A service symptom requires investigation." in cast("str", self.posts[0][1]["body"])
        job = self.store.get(self.key)
        report = cast("Doc", cast("Doc", job["result"])["report"])
        assert report["issue_number"] == 0
        assert job["issue"] == REVIEW_ANCHOR_ISSUE
        assert job["attempts"] == 1

    def test_closed_or_unmarked_anchor_stops_before_any_paid_analysis(self) -> None:
        """A closed or unmarked anchor issue stops before any paid analysis."""
        self.managed()
        self.github.request.side_effect = None
        catalog = cast("ManagedEngine", self.engine).catalog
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
                    catalog.issue(self.github, catalog.route(f.event()))
        self.model.match.assert_not_called()
        self.model.analyze.assert_not_called()

    def test_ambiguous_marker_rejected_with_valid_headroom(self) -> None:
        """Reject copied, duplicate and competing topic markers on otherwise valid issues."""
        self.managed()
        row = self.github.request("GET", "/issues/17")
        marker = str(row["body"])
        self.github.request.side_effect = None
        self.github.request.return_value = row
        catalog = ManagedCatalog()
        route = catalog.route(f.event())
        row["body"] = f"Heading\r\n{marker}\r\nDetails"
        catalog.issue(self.github, route)
        for body in (
            f"> {marker}",
            f"{marker} copied",
            f"{marker}\n{marker}",
            f"{marker}\n<!-- socrat-spi-catalog:v1:probes -->",
            [marker],
        ):
            with self.subTest(body=body):
                row["body"] = body
                with pytest.raises(Failure, match="CATALOG_TARGET_UNAVAILABLE"):
                    catalog.issue(self.github, route)

    def test_unwritable_anchor_stops_before_analysis(self) -> None:
        """No match candidate may pass without valid headroom and an unlocked target."""
        self.managed()
        row = self.github.request("GET", "/issues/17")
        self.github.request.side_effect = None
        self.github.request.return_value = row
        catalog = ManagedCatalog()
        route = catalog.route(f.event())
        for count in (None, -1, True, "0", 2500, 2501):
            row["comments"] = count
            code = "CATALOG_TARGET_FULL" if count in (2500, 2501) else "CATALOG_TARGET_UNAVAILABLE"
            with self.subTest(count=count), pytest.raises(Failure, match=code):
                catalog.issue(self.github, route)
        row.update(comments=2499, locked=True)
        with pytest.raises(Failure, match="CATALOG_TARGET_LOCKED"):
            catalog.issue(self.github, route)
        row.update(locked=False)
        catalog.issue(self.github, route)
        row.update(comments=2500)
        with pytest.raises(Failure, match="CATALOG_TARGET_FULL"):
            self.engine.run_v1("match", self.data)
        self.model.analyze.assert_not_called()
        assert not self.posts

    def test_full_after_analysis_preserves_report_without_write_intent(self) -> None:
        """An anchor can fill while the model is working."""
        self.managed()
        for stage in ("match", "collect", "analyze"):
            self.data = self.engine.run_v1(stage, self.data)
        row = self.github.request("GET", "/issues/17")
        self.github.request.side_effect = None
        self.github.request.return_value = {**row, "comments": 2500}
        self.github.request.reset_mock()
        with pytest.raises(Failure, match="CATALOG_TARGET_FULL"):
            self.engine.run_v1("publish", self.data)
        self.github.request.assert_called_once_with("GET", "/issues/17")
        job = self.store.get(self.key)
        assert not job["intent"]
        assert cast("Doc", job["result"])["report"]
        self.model.analyze.assert_called_once()

    def test_full_anchor_blocks_s3_upload(self) -> None:
        """Recheck capacity after analysis before spending on evidence storage."""
        self.managed()
        engine = cast("ManagedEngine", self.engine)
        engine.storage_backend = "s3"
        for stage in ("match", "collect", "analyze"):
            self.data = self.engine.run_v1(stage, self.data)
        row = self.github.request("GET", "/issues/17")
        self.github.request.side_effect = None
        self.github.request.return_value = {**row, "comments": 2500}
        with patch.object(self.engine, "upload_evidence") as upload:
            with pytest.raises(Failure, match="CATALOG_TARGET_FULL"):
                self.engine.run_v1("publish", self.data)
            upload.assert_not_called()
        assert not self.store.get(self.key)["intent"]

    def test_rotation_checkpoint_precedes_collection(self) -> None:
        """A failed collection must not lose the remap or advance the stage."""
        self.managed()
        self.data = self.engine.run_v1("match", self.data)
        catalog = rotated_catalog()
        cast("ManagedEngine", self.engine).catalog = catalog
        self.evidence.collect.side_effect = Failure("COLLECT_FAILED")
        with pytest.raises(Failure, match="COLLECT_FAILED"):
            self.engine.run_v1("collect", self.data)
        job = self.store.get(self.key)
        assert job["stage"] == 1
        result = cast("Doc", job["result"])
        assert cast("Doc", result["catalog_route"])["issue"] == catalog.aliases[17]

    def test_rotation_checkpoint_survives_full_successor(self) -> None:
        """Keep the new destination without advancing a failed publication."""
        self.managed()
        for stage in ("match", "collect", "analyze"):
            self.data = self.engine.run_v1(stage, self.data)
        record = cast("Doc", self.store.get(self.key)["result"])
        record["publication_backend"] = "legacy"
        with self.store.db() as db:
            db.execute("UPDATE jobs SET result=? WHERE id=?", (json.dumps(record), self.key))
            db.execute("INSERT INTO job_failure_budget VALUES(?, ?)", (self.key, MAX_FAILURES - 1))
        catalog = rotated_catalog()
        cast("ManagedEngine", self.engine).catalog = catalog
        row = self.github.request("GET", "/issues/999")
        self.github.request.side_effect = None
        self.github.request.return_value = {**row, "comments": 2500}
        with pytest.raises(Failure, match="CATALOG_TARGET_FULL"):
            self.engine.run_v1("publish", self.data)
        job = self.store.get(self.key)
        assert job["stage"] == ANALYZED_STAGE
        assert job["state"] == "dead"
        assert job["error"] == "CATALOG_TARGET_FULL"
        assert not job["intent"]
        result = cast("Doc", job["result"])
        assert cast("Doc", result["catalog_route"])["issue"] == catalog.aliases[17]

    def test_rotation_after_analysis_preserves_report_and_writes_once(self) -> None:
        """A queued report can migrate before the first POST, without re-analysis."""
        self.managed()
        for stage in ("match", "collect", "analyze"):
            self.data = self.engine.run_v1(stage, self.data)
        before = cast("Doc", self.store.get(self.key)["result"])
        cast("ManagedEngine", self.engine).catalog = rotated_catalog()
        self.engine.run_v1("publish", self.data)
        after = cast("Doc", self.store.get(self.key)["result"])
        assert before["report"] == after["report"]
        assert before["match"] == after["match"]
        assert [path for path, _ in self.posts] == ["/issues/999/comments"]
        self.model.analyze.assert_called_once()

    def test_rotation_never_redirects_an_existing_intent(self) -> None:
        """Reconcile a possibly committed write against the old marker only."""
        self.managed()
        for stage in ("match", "collect", "analyze"):
            self.data = self.engine.run_v1(stage, self.data)
        with self.store.db() as db:
            db.execute(
                "UPDATE jobs SET intent=? WHERE id=?",
                (json.dumps({"number": 17}), self.key),
            )
        cast("ManagedEngine", self.engine).catalog = rotated_catalog()
        self.github.reconcile.return_value = REVIEW_ANCHOR_ISSUE
        self.github.request.reset_mock()
        self.engine.run_v1("publish", self.data)
        self.github.reconcile.assert_called_once()
        assert self.github.reconcile.call_args.args[1] == REVIEW_ANCHOR_ISSUE
        self.github.request.assert_not_called()
        assert not self.posts
        self.model.analyze.assert_called_once()

    def test_rotation_validates_recovery_topic_and_alias(self) -> None:
        """Reject mixed topics and remap both persisted and legacy recovery records."""
        old = ManagedCatalog().route(f.event(), previous=17)
        new = rotated_catalog()
        for prior in ({}, {"catalog_route": old}):
            record: Doc = {**prior, "resolved_issue": 17}
            assert new.resume(record, f.event("resolved"))["issue"] == new.aliases[17]
            assert record["resolved_issue"] == new.aliases[17]
            checkpoint = json.dumps(record, sort_keys=True)
            retry = json.loads(checkpoint)
            new.resume(retry, f.event("resolved"))
            assert json.dumps(retry, sort_keys=True) == checkpoint
        for bad in (
            {**old, "topic": "lms"},
            {**old, "issue": 12},
            {**old, "version": True},
        ):
            with pytest.raises(Failure, match="INVALID_CATALOG_TARGET"):
                new.current_route(bad)
        with pytest.raises(Failure, match="INVALID_CATALOG_TARGET"):
            new.resume({"catalog_route": old, "resolved_issue": 12}, f.event("resolved"))

    def test_topic_comment_churn_does_not_repeat_paid_work(self) -> None:
        """Comment churn on publish never triggers a snapshot retry or re-analysis."""
        self.managed()
        for stage in ("match", "collect", "analyze"):
            self.data = self.engine.run_v1(stage, self.data)
        self.github.open_signature.side_effect = AssertionError("No global snapshot retry allowed")
        self.data = self.engine.run_v1("publish", self.data)
        assert self.data["status"] == "complete"
        self.model.analyze.assert_called_once()

    def test_topic_observation_rejects_untrusted_labels(self) -> None:
        """Unknown labels are not forwarded to production logs."""
        with patch("builtins.print") as output:
            log_event("primary_post_returned", topic="private")
        assert "topic" not in json.loads(output.call_args.args[0])

    def check_primary_failure(
        self, code: str, label: str, *, clear: bool, unmapped: bool = False
    ) -> None:
        """Rehearse write outcomes without exposing a marker or changing intent handling."""
        self.managed()
        for stage in ("match", "collect", "analyze"):
            self.data = self.engine.run_v1(stage, self.data)
        original = self.github.request.side_effect

        def fail(method: str, path: str, body: object = None) -> Doc:
            if method == "POST":
                if unmapped:
                    cast("ManagedEngine", self.engine).catalog.by_issue.clear()
                raise Failure(code)
            return cast("Doc", original(method, path, body))

        self.github.request.side_effect = fail
        with patch("builtins.print") as output, pytest.raises(Failure):
            self.engine.run_v1("publish", self.data)
        records = [json.loads(call.args[0]) for call in output.call_args_list]
        (row,) = [r for r in records if r["event"] == "primary_post_failed"]
        assert row.get("topic") == (None if unmapped else "review")
        assert row["code"] == label
        fields = {"event", "code", "level", "service", "component", "msg", "ts"}
        assert set(row) == (fields if unmapped else fields | {"topic"})
        assert (self.store.get(self.key)["intent"] is None) is clear
        self.model.analyze.assert_called_once()

    def test_unmapped_comment_failure(self) -> None:
        """Keep the outcome without attributing it to a replacement anchor."""
        self.check_primary_failure("HTTP_503", "HTTP_503", clear=False, unmapped=True)

    def test_comment_rejection(self) -> None:
        """A 403 is attributable to a topic, not automatically a full anchor."""
        self.check_primary_failure("HTTP_403", "HTTP_403", clear=True)

    def test_comment_timeout(self) -> None:
        """Timeout does not erase the original intent."""
        self.check_primary_failure("HTTP_408", "HTTP_408", clear=False)

    def test_comment_server_error(self) -> None:
        """A server error may hide a successful write."""
        self.check_primary_failure("HTTP_503", "HTTP_503", clear=False)

    def test_comment_non_http_error(self) -> None:
        """Only bounded HTTP codes survive the additional projection."""
        self.check_primary_failure("UPSTREAM_NETWORK_ERROR", "OTHER_FAILURE", clear=False)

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
            return cast("Doc", original(method, path, body))

        self.github.request.side_effect = fail
        with pytest.raises(Failure):
            self.engine.run_v1("publish", self.data)
        job = self.store.get(self.key)
        assert "17" in cast("str", job["intent"])
        self.model.analyze.assert_called_once()

    def test_high_impact_probe_is_promoted_without_another_analysis_call(self) -> None:
        """A high-impact report promotes the route without another paid analysis."""
        self.managed()
        event = cast("Doc", self.store.get(self.key)["event"])
        event["labels"] = {"alertname": "NewServiceFailure", "severity": "warning"}
        with self.store.db() as c:
            c.execute("UPDATE jobs SET event=? WHERE id=?", (json.dumps(event), self.key))
        report = f.report()
        report["severity"] = "high"
        self.model.analyze.return_value = report
        with patch("builtins.print") as output:
            for stage in ("match", "collect", "analyze", "publish"):
                self.data = self.engine.run_v1(stage, self.data)
        records = [json.loads(call.args[0]) for call in output.call_args_list]
        (observed,) = [r for r in records if r["event"] == "primary_post_returned"]
        assert observed["topic"] == "review"
        row = self.store.get(self.key)
        original_route = cast("Doc", cast("Doc", row["result"])["catalog_original_route"])
        assert original_route["issue"] == HIGH_IMPACT_PROMOTED_FROM
        assert row["issue"] == REVIEW_ANCHOR_ISSUE
        self.model.analyze.assert_called_once()

    def test_s3_diagnostics_are_verified_before_comment_and_kept_private(self) -> None:
        """S3 evidence is verified before commenting and never leaks raw bytes."""
        self.managed()
        bundle = prepare_bundle(
            f.event(),
            {},
            [{"name": "logs.json", "content": "private diagnostic bytes"}],
        )
        self.evidence.collect.return_value = {"bundle": bundle}
        engine = cast("ManagedEngine", self.engine)
        engine.storage_backend = "s3"
        engine.storage = Mock()

        def verify(key: str, raw: bytes) -> Doc:
            assert len(self.posts) == 0
            return {
                "bucket": "spi-evidence",
                "key": key,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "size": len(raw),
                "verified": True,
            }

        engine.storage.ensure_object.side_effect = verify
        with patch.dict(
            "os.environ",
            {"SPI_EVIDENCE_PUBLIC_ORIGIN": "https://rustfs.socrat.alchemmist.xyz"},
        ):
            for stage in ("match", "collect", "analyze", "publish"):
                self.data = self.engine.run_v1(stage, self.data)
        body = cast("str", self.posts[0][1]["body"])
        assert "https://rustfs.socrat.alchemmist.xyz/spi/v1/" in body
        assert "private diagnostic bytes" not in body
        assert engine.storage.ensure_object.call_count >= EVIDENCE_VERIFY_MIN_CALLS
        self.model.analyze.assert_called_once()


class ProductionContractTests(unittest.TestCase):
    """Static guarantees over the production service wiring."""

    def test_every_production_github_client_blocks_new_issue_creation(self) -> None:
        """Every GitHub client built in serve() disables automatic issue creation."""
        tree = ast.parse(inspect.getsource(serve))
        clients = [
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "GitHub"
        ]
        assert len(clients) >= GITHUB_CLIENT_MIN_COUNT
        for node in clients:
            flags = [k.value for k in node.keywords if k.arg == "allow_issue_creation"]
            assert len(flags) == 1
            assert ast.literal_eval(flags[0]) is False


class ResolutionAliasTests(unittest.TestCase):
    """Alias resolution after the original episode completed."""

    store: Store

    setUp = f.CoreTests.setUp
    tearDown = f.CoreTests.tearDown

    def test_resolved_episode_follows_alias_without_rewriting_old_job(self) -> None:
        """A resolved episode routes via the alias without rewriting the old job."""
        old = cast("str", self.store.enqueue(f.event())["job_id"])
        self.store.claim()
        self.store.save(old, 4, {}, state="complete", issue=RESOLVED_LMS_ISSUE)
        key = cast("str", self.store.enqueue(f.event("resolved"))["job_id"])
        github = Mock()
        model = Mock()
        evidence = Mock()
        evidence.collect.return_value = {}
        posts: list[Doc] = []

        def request(method: str, path: str, body: object = None) -> Doc:
            if method == "GET":
                assert path == "/issues/21"
                return {
                    "number": ALIASED_LMS_ISSUE,
                    "state": "open",
                    "comments": 0,
                    "title": "[SPI] LMS",
                    "body": "<!-- socrat-spi-catalog:v1:lms -->",
                }
            assert path == "/issues/21/comments"
            posts.append(cast("Doc", body))
            return {"id": 555}

        github.request.side_effect = request
        engine_factory = cast("CatalogEngineFactory", Engine)
        engine = engine_factory(
            self.store, github, model, evidence, write=True, catalog=ManagedCatalog()
        )
        data = engine.claim({"execution_id": "1001", "workflow_revision": "durable-v1"})
        assert data["job_id"] == key
        for stage in ("match", "collect", "analyze", "publish"):
            data = engine.run_v1(stage, data)
        assert data["status"] == "complete"
        assert self.store.get(old)["issue"] == RESOLVED_LMS_ISSUE
        assert self.store.get(key)["issue"] == ALIASED_LMS_ISSUE
        assert cast("Doc", self.store.get(key)["result"])["resolved_issue"] == ALIASED_LMS_ISSUE
        assert len(posts) == 1
        assert "does not establish root-cause remediation" in cast("str", posts[0]["body"])
        model.match.assert_not_called()
        model.analyze.assert_not_called()
