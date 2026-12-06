# Not scheduled: Nested suite omitted by the previous root-only inventory; dependency and execution safety review required before scheduling.
"""Snapshot churn tests use no provider, GitHub, storage or queue network writes."""

import copy
import hashlib
import unittest
from types import SimpleNamespace
from typing import NamedTuple, Protocol, TypedDict, cast
from unittest.mock import Mock, patch

import pytest
import test_triage as f
from core import Failure, Store, digest
from evidence_bundle import prepare_bundle, storage_objects
from integrations import GitHub, Model
from service import Engine, ModelApi
from telegram_links import Links

GOOD = {"issue_number": 0, "reason": "Different problem", "confidence": "low"}

# The canonical issue fixture holds 61 issues and the matcher covers them in
# six partition batches; one closed nominee removes exactly one reviewed issue.
ISSUE_COUNT = 61
MATCH_PARTITION_CALLS = 6
REVIEWED_AFTER_CLOSURE = ISSUE_COUNT - 1
RETAINED_REVIEWS_AFTER_MUTATION = MATCH_PARTITION_CALLS - 1

# Loop-shaped pinned expectations: the deferral injected on the eighth
# selection call, the restart re-selection batches and the probe counts.
DEFER_ON_CALL = 8
RESTART_SELECTION_CALLS = 4
OPEN_SIGNATURE_PASSES = 2
SAFE_DEFERRAL_ATTEMPTS = 20
PREPARED_JOB_COUNT = 4

# The claim-annotated mutation-by-job matrix in the partition survival test:
# the first job mutates a comment, the second inserts an issue, the third
# deletes one and the fourth only reorders the catalog.
UPDATE_JOB = 0
INSERT_JOB = 1
DELETE_JOB = 2
REORDER_JOB = 3


class IssueRow(TypedDict):
    """Fake GitHub issue row served by the issues fixture."""

    number: int
    updated_at: str
    title: str
    body: str
    recent_comments: list[str]


class ReviewItem(TypedDict):
    """Single LLM review entry stored in a match proof."""

    content: str
    decision: dict[str, object]


class ProofProgress(TypedDict, total=False):
    """Progress payload captured from the matcher via on_progress."""

    reviews: list[ReviewItem]
    snapshot: list[dict[str, object]]
    selection: dict[str, object]


class MatchResult(TypedDict, total=False):
    """Result payload returned by the matcher after analysis."""

    reviewed_numbers: list[int]
    candidates: list[dict[str, object]]


class PayloadFn(Protocol):
    """Callable building matcher request payloads."""

    def __call__(self, *args: object, **kwargs: object) -> dict[str, object]:
        """Return a request payload for the matcher."""
        ...


class PreparedModel(Protocol):
    """Duck-type of integrations.Model produced by the prepare fixture."""

    call: Mock
    payload: PayloadFn

    def match(
        self, event: object, issues: object, *args: object, **kwargs: object
    ) -> MatchResult:
        """Run the matcher; return its result payload."""
        ...


class ChurnHarness(NamedTuple):
    """Engine and fixtures assembled for one churn publication run."""

    issues: list[IssueRow]
    original: list[IssueRow]
    github: Mock
    model: PreparedModel
    links: Links
    engine: Engine


class ReviewReuseTests(unittest.TestCase):
    """Tests for review snapshot reuse."""

    def issues(self) -> list[IssueRow]:
        """Build the canonical issue fixture list."""
        return [
            {
                "number": i,
                "updated_at": "first",
                "title": "[SPI] incident",
                "body": "body",
                "recent_comments": ["comment"],
            }
            for i in range(1, 62)
        ]

    def prepare(
        self, issues: list[IssueRow], event: object | None = None
    ) -> tuple[PreparedModel, ProofProgress]:
        """Set the model snapshot and run one matching step."""
        m = cast("PreparedModel", Model(Mock(), "fake"))
        m.call = Mock(return_value=GOOD)
        saved: list[ProofProgress] = []
        m.match(
            event or f.event(),
            issues,
            on_progress=lambda p: saved.append(copy.deepcopy(p)),
        )
        assert m.call.call_count == MATCH_PARTITION_CALLS
        return m, saved[-1]

    def test_four_jobs_exact_partitions_survive_updates_inserts_deletes_reordering(
        self,
    ) -> None:
        """Verify partitions survive updates, inserts, deletes and reordering."""
        original = self.issues()
        for index in range(PREPARED_JOB_COUNT):
            stamp = f"2026-11-03T13:00:0{index}Z"
            m, proof = self.prepare(original, f.event(start=stamp))
            current = copy.deepcopy(original)
            if index == UPDATE_JOB:
                current[15]["recent_comments"].append("bot publication")
            elif index == INSERT_JOB:
                current.insert(0, {**current[0], "number": 99})
            elif index == DELETE_JOB:
                current.pop(15)
            else:
                current.reverse()
            m.call.reset_mock()
            saved: list[dict[str, list[object]]] = []
            result = m.match(
                f.event(start=stamp),
                current,
                proof,
                lambda p, saved=saved: saved.append(copy.deepcopy(p)),
            )
            expected = 1 if index != REORDER_JOB else 0
            assert m.call.call_count == expected
            assert set(result["reviewed_numbers"]) == {x["number"] for x in current}
            retained = [r for r in proof["reviews"] if r in saved[0]["reviews"]]
            expected_retained = (
                RETAINED_REVIEWS_AFTER_MUTATION
                if index in (UPDATE_JOB, DELETE_JOB)
                else MATCH_PARTITION_CALLS
            )
            assert len(retained) == expected_retained
            assert proof["snapshot"] == original

    def test_owner_model_prompt_and_content_proofs_fail_closed(self) -> None:
        """Verify owner, prompt and content proofs fail closed."""
        issues = self.issues()
        m, proof = self.prepare(issues)
        m.call.reset_mock()
        m.match(f.event(start="2026-11-03T14:00:00Z"), issues, proof)
        assert m.call.call_count == MATCH_PARTITION_CALLS
        m.call.reset_mock()
        with patch("integrations.SYSTEM", "new prompt"):
            m.match(f.event(), issues, proof)
        assert m.call.call_count == MATCH_PARTITION_CALLS
        base_payload = m.payload
        m.payload = lambda *args, **kwargs: dict(
            base_payload(*args, **kwargs), model="different-model"
        )
        m.call.reset_mock()
        with pytest.raises(Failure, match="LLM_ACCOUNTING_CONTRACT_MISMATCH"):
            m.match(f.event(), issues, proof)
        m.call.assert_not_called()  # Unknown model fails accounting, never trusts the old proof.
        m.payload = base_payload
        for mutation in ("overlap", "content", "decision", "snapshot"):
            bad = copy.deepcopy(proof)
            if mutation == "overlap":
                bad["reviews"].append(copy.deepcopy(bad["reviews"][0]))
            elif mutation == "content":
                bad["reviews"][0]["content"] = "bad"
            elif mutation == "decision":
                bad["reviews"][0]["decision"]["issue_number"] = 999
            else:
                bad["snapshot"][0]["body"] = "changed"
            m.call.reset_mock()
            with pytest.raises(Failure):
                m.match(f.event(), issues, bad)
            m.call.assert_not_called()

    def test_transfer_persisted_before_admission_and_legacy_never_rebound(self) -> None:
        """Verify transfers persist before admission and never rebind legacy."""
        issues = self.issues()
        m, proof = self.prepare(issues)
        current = copy.deepcopy(issues)
        current[0]["updated_at"] = "second"
        saved: list[ProofProgress] = []
        m.call = Mock(side_effect=Failure("LLM_ADMISSION_DEFERRED"))
        with pytest.raises(Failure):
            m.match(f.event(), current, proof, saved.append)
        assert len(saved[0]["reviews"]) == RETAINED_REVIEWS_AFTER_MUTATION
        m.call = Mock(return_value=GOOD)
        m.match(f.event(), current, {"version": 2, **proof, "contract": "unknown"})
        assert m.call.call_count == MATCH_PARTITION_CALLS

    def test_closed_nominee_is_removed_and_semantic_final_recomputed(self) -> None:
        """Verify closed nominees are removed and semantics recomputed."""
        issues = self.issues()
        m = cast("PreparedModel", Model(Mock(), "fake"))
        saved: list[ProofProgress] = []

        def choose(
            _task: object,
            data: dict[str, list[IssueRow]],
            _schema: object,
            _deadline: object,
        ) -> dict[str, object]:
            return dict(GOOD, issue_number=data["open_issues"][0]["number"])

        m.call = Mock(side_effect=choose)
        m.match(f.event(), issues, on_progress=lambda p: saved.append(copy.deepcopy(p)))
        current = issues[1:]
        m.call.reset_mock()
        result = m.match(f.event(), current, saved[-1])
        assert 1 not in [x["number"] for x in result["candidates"]]
        assert len(result["reviewed_numbers"]) == REVIEWED_AFTER_CLOSURE
        assert (
            m.call.call_count > 1
        )  # invalidated batch plus semantic nominee reduction

    def test_selection_proof_survives_repeated_restart_deferral(self) -> None:
        """Verify selection proofs survive repeated restart deferrals."""
        issues = self.issues()
        m = cast("PreparedModel", Model(Mock(), "fake"))
        saved: list[ProofProgress] = []
        calls = [0]

        def choose(
            _task: object,
            data: dict[str, list[IssueRow]],
            _schema: object,
            _deadline: object,
        ) -> dict[str, object]:
            calls[0] += 1
            if calls[0] == DEFER_ON_CALL:
                msg = "LLM_ADMISSION_DEFERRED"
                raise Failure(msg)
            return dict(GOOD, issue_number=data["open_issues"][0]["number"])

        m.call = Mock(side_effect=choose)
        with pytest.raises(Failure):
            m.match(
                f.event(), issues, on_progress=lambda p: saved.append(copy.deepcopy(p))
            )
        first = saved[-1]["selection"]
        assert len(cast("list[object]", first["comparisons"])) == 1
        proof = copy.deepcopy(saved[-1])
        m.call = Mock(side_effect=Failure("LLM_ADMISSION_DEFERRED"))
        with pytest.raises(Failure):
            m.match(f.event(), issues, proof, lambda p: saved.append(copy.deepcopy(p)))
        assert saved[-1]["selection"] == proof["selection"]
        m.call = Mock(
            side_effect=lambda _task, data, *_args: dict(
                GOOD, issue_number=data["open_issues"][0]["number"]
            )
        )
        m.match(f.event(), issues, saved[-1])
        assert m.call.call_count == RESTART_SELECTION_CALLS

    def test_cheap_signature_same_universe_without_comments(self) -> None:
        """Verify cheap signatures agree without comment data."""
        g = GitHub(Mock(), "unused")
        issues_probe = Mock(return_value=self.issues())
        comments_probe = Mock()
        cast("Mock", g).issues = issues_probe
        cast("Mock", g).comments = comments_probe
        assert g.open_signature() == digest(
            [(x["number"], x["updated_at"]) for x in self.issues()]
        )
        assert issues_probe.call_count == OPEN_SIGNATURE_PASSES
        comments_probe.assert_not_called()


class EarlyFenceTests(unittest.TestCase):
    """Tests for the early publication fence."""

    # Declared at class level so the rebind below (self.store = Store(self.store.path))
    # stays an attribute assignment rather than a method-local definition.
    store: Store
    engine: Engine
    github: Mock
    model: Mock
    evidence: Mock

    setUp = f.EngineTests.setUp
    tearDown = f.EngineTests.tearDown

    def test_twenty_safe_deferrals_zero_analysis_preserve_cache_and_budget(
        self,
    ) -> None:
        """Verify safe deferrals preserve cache and budget at zero analysis."""
        key = cast("str", self.store.enqueue(f.event())["job_id"])
        self.store.claim()
        proof = {"private": "fake-proof"}
        for _ in range(SAFE_DEFERRAL_ATTEMPTS):
            self.store.save(
                key,
                2,
                {
                    "match": {},
                    "match_progress_v3": proof,
                    "open_signature": "old",
                    "evidence": {},
                },
            )
            self.github.open_signature.side_effect = None
            self.github.open_signature.return_value = "new"
            with pytest.raises(Failure) as e:
                self.engine.run("analyze", key)
            assert e.value.code == "OPEN_SPI_CHANGED"
            row = self.store.get(key)
            assert row["stage"] == 0
            assert row["state"] == "retry"
            assert cast("int", row["available"]) - cast("int", row["updated"]) <= (
                SAFE_DEFERRAL_ATTEMPTS
            )
            result = cast("dict[str, object]", row["result"])
            assert result["match_progress_v3"] == proof
            with self.store.db() as c:
                c.execute("update jobs set available=0 where id=?", (key,))
            self.store.claim()
        self.model.analyze.assert_not_called()
        with self.store.db() as c:
            assert (
                c.execute("select count(*) from job_failure_budget").fetchone()[0] == 0
            )

    def test_rollback_result_reset_retains_separate_checkpoint(self) -> None:
        """Verify rollback resets results but retains checkpoints."""
        model = Model(Mock(), "fake")
        stub = Mock(return_value=GOOD)
        cast("Mock", model).call = stub
        self.engine.model = cast("ModelApi", model)
        self.github.snapshot.return_value = ReviewReuseTests().issues()
        key = cast("str", self.store.enqueue(f.event())["job_id"])
        self.store.claim()
        self.engine.run("match", key)
        checkpoint = self.store.match_checkpoint(key)
        assert checkpoint is not None
        proof = copy.deepcopy(checkpoint)
        assert len(cast("list[ReviewItem]", proof["reviews"])) == MATCH_PARTITION_CALLS
        # Emulate the old reset without executing or deploying an old worker.
        self.store.save(key, 0, {"publication_backend": "s3"}, state="processing")
        self.store = Store(self.store.path)
        self.engine.store = self.store
        stub.reset_mock()
        self.engine.run("match", key)
        stub.assert_not_called()
        assert self.store.match_checkpoint(key) == proof

    def test_unsafe_intent_not_cleared_or_patient(self) -> None:
        """Verify unsafe intent is never cleared or made patient."""
        key = cast("str", self.store.enqueue(f.event())["job_id"])
        self.store.claim()
        self.store.save(
            key, 3, {"publication_backend": "legacy"}, intent='{"number":7}'
        )
        job = self.store.get(key)
        with pytest.raises(Failure) as e:
            self.engine.invalidate_snapshot(
                key, cast("dict[str, object]", job["result"]), job
            )
        assert e.value.code == "WRITE_NEEDS_REVIEW"
        after = self.store.get(key)
        assert after["intent"] == job["intent"]
        for _ in range(8):
            self.store.fail(key, "OPEN_SPI_CHANGED")
        final = self.store.get(key)
        assert final["state"] == "dead"


class ChurnPublicationTests(unittest.TestCase):
    """Tests for publication under catalog churn."""

    # See EarlyFenceTests: the annotation keeps self.store a class-level attribute.
    store: Store
    engine: Engine
    github: Mock
    model: Mock
    evidence: Mock
    # Immutable bundle writes recorded by the churn harness uploads.
    stored: dict[str, bytes]

    setUp = f.EngineTests.setUp
    tearDown = f.EngineTests.tearDown

    def test_four_prepared_jobs_eventually_publish_after_own_bot_updates(self) -> None:
        """Verify four prepared jobs publish after their own bot updates."""
        now = [1000]
        with patch("core.time.time", side_effect=lambda: now[0]):
            harness = self._churn_harness()
            jobs = self._enqueue_prepared_jobs(harness)
            publications = self._publish_prepared_jobs(harness, now, jobs)
        assert len(publications) == PREPARED_JOB_COUNT
        assert harness.issues[1:] == harness.original[1:]

    def _churn_harness(self) -> ChurnHarness:
        """Build one churn engine with a live issue fixture and S3-style storage."""
        issues = ReviewReuseTests().issues()
        original = copy.deepcopy(issues)
        github = Mock()
        github.snapshot.side_effect = lambda: copy.deepcopy(issues)
        github.open_signature.side_effect = lambda: digest(
            [(x["number"], x["updated_at"]) for x in issues]
        )
        model = cast("PreparedModel", Model(Mock(), "fake"))
        cast("Mock", model).call = Mock(
            side_effect=lambda _task, data, *_args: dict(
                GOOD,
                issue_number=1
                if any(x["number"] == 1 for x in data["open_issues"])
                else 0,
            )
        )
        cast("Mock", model).analyze = Mock(side_effect=lambda *_args: f.report(1))
        evidence = Mock()
        bundle_count = [0]

        def collect(event: dict[str, object]) -> dict[str, object]:
            bundle_count[0] += 1
            return {
                "bundle": prepare_bundle(
                    event,
                    {},
                    [{"name": "logs.json", "content": "fake " + str(bundle_count[0])}],
                )
            }

        evidence.collect.side_effect = collect
        self.stored = {}
        storage = Mock()

        def upload(key: str, raw: bytes) -> dict[str, object]:
            stored = self.stored
            if key in stored:
                assert stored[key] == raw
            stored[key] = raw
            return {
                "bucket": "spi-evidence",
                "key": key,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "size": len(raw),
                "verified": True,
            }

        storage.ensure_object.side_effect = upload
        links = Links(self.store, Mock(), guarded_protocol=True)
        engine = Engine(
            self.store,
            github,
            cast("ModelApi", model),
            evidence,
            write=True,
            storage=storage,
            storage_backend="s3",
            delivery=SimpleNamespace(links=links, signal=Mock()),
        )
        return ChurnHarness(issues, original, github, model, links, engine)

    def _enqueue_prepared_jobs(
        self, harness: ChurnHarness
    ) -> list[tuple[str, dict[str, object]]]:
        """Prepare four jobs, none holding a live lease after setup."""
        jobs: list[tuple[str, dict[str, object]]] = []
        for index in range(PREPARED_JOB_COUNT):
            event = f.event(start=f"2026-11-03T13:00:0{index}Z")
            key = cast("str", self.store.enqueue(event)["job_id"])
            assert self.store.claim()["job_id"] == key
            harness.engine.run("match", key)
            harness.engine.run("collect", key)
            harness.engine.run("analyze", key)
            row = self.store.get(key)
            # Prepared jobs must not hold a live exclusive lease during setup.
            self.store.save(
                key, 3, cast("dict[str, object]", row["result"]), state="retry"
            )
            with self.store.db() as c:
                c.execute("update jobs set available=999999,lease=0 where id=?", (key,))
            episode = cast("str", event["episode"])
            harness.links.record_card_receipt(
                episode,
                {
                    "key": "Test/spi/" + episode,
                    "episode": episode,
                    "immutable_key": True,
                    "copies": [
                        {"chat_id": 1, "message_id": index + 1},
                        {"chat_id": 2, "message_id": index + 1},
                    ],
                },
            )
            jobs.append((key, event))
        return jobs

    def _publish_prepared_jobs(
        self,
        harness: ChurnHarness,
        now: list[int],
        jobs: list[tuple[str, dict[str, object]]],
    ) -> list[str]:
        """Publish each prepared job after its own bot publication went stale."""
        publications: list[str] = []

        def post(method: str, path: str, body: dict[str, str]) -> dict[str, object]:
            assert method == "POST"
            assert path == "/issues/1/comments"
            assert "fake " not in body["body"]
            n = 800 + len(publications)
            url = "https://github.com/alchemmist/homelab/issues/1#issuecomment-" + str(
                n
            )
            publications.append(url)
            harness.issues[0]["updated_at"] = str(n)
            harness.issues[0]["recent_comments"].append("own bot publication " + str(n))
            return {"id": n, "html_url": url}

        harness.github.request.side_effect = post
        # First prepared job writes; each following prepared report is now stale.
        for index, (key, event) in enumerate(jobs):
            episode = cast("str", event["episode"])
            with self.store.db() as c:
                c.execute("update jobs set available=? where id=?", (now[0], key))
            assert self.store.claim()["job_id"] == key
            if index:
                before = harness.model.call.call_count
                with pytest.raises(Failure, match="OPEN_SPI_CHANGED"):
                    harness.engine.run("publish", key)
                now[0] += 21
                assert self.store.claim()["job_id"] == key
                harness.engine.run("match", key)
                assert harness.model.call.call_count - before == 1
                harness.engine.run("collect", key)
                harness.engine.run("analyze", key)
            harness.engine.run("publish", key)
            finished = self.store.get(key)
            assert finished["state"] == "complete"
            harness.engine.run("publish", key)
            finished = self.store.get(key)
            assert finished["state"] == "complete"
            snapshot = cast("dict[str, object]", harness.links.snapshot(episode))
            assert snapshot["url"] == publications[-1]
            harness.links.request = Mock(
                return_value=(
                    200,
                    {
                        "key": "Test/spi/" + episode,
                        "updated": [
                            {"chat_id": 1, "message_id": index + 1},
                            {"chat_id": 2, "message_id": index + 1},
                        ],
                        "pending": [],
                    },
                )
            )
            harness.links.once()
            assert (
                cast("dict[str, object]", harness.links.snapshot(episode))["state"]
                == "applied"
            )
            harness.links.request.assert_called_once()
            for object_key, raw in storage_objects(self._churn_bundle(key)):
                assert self.stored[object_key] == raw
            self.store = Store(self.store.path)
            harness.engine.store = self.store
        return publications

    def _churn_bundle(self, key: str) -> dict[str, object]:
        """Return the published evidence bundle row persisted under key."""
        row = self.store.get(key)
        result = cast("dict[str, object]", row["result"])
        evidence = cast("dict[str, object]", result["evidence"])
        return cast("dict[str, object]", evidence["bundle"])
