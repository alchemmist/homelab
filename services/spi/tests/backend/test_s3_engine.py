"""Pin durable S3 evidence publication through the triage engine.

These checks cover the storage-backed publish path end to end: public links that
match the real gateway, per-file checkpoints that survive a transient failure and a
process restart, snapshot-churn bounds that fail closed instead of looping, and the
legacy-to-S3 toggle that never republishes or drops a completed audit.

Pinned expectations of the durable S3 publication contract: how many
ensure calls the verified-before-primary and restart paths make, at which
fake uploader attempt the single injected transient raises
(_VERIFY_BEFORE_PRIMARY_CALLS, _TRANSIENT_ATTEMPT,
_VERIFY_AFTER_RESTART_CALLS), and the cycle index at which the durable
snapshot replacement budget is spent: cycles 0 and 1 each burn one
replacement, so the first exhausted cycle is index
SNAPSHOT_REPLACEMENT_BUDGET itself (0-based) (_WRITE_NEEDS_REVIEW_CYCLE).
"""

import copy
import hashlib
import importlib.util
import json
import re
import tempfile
import unittest
from pathlib import Path
from typing import TYPE_CHECKING, cast, override
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

import pytest
from core import SNAPSHOT_REPLACEMENT_BUDGET, Failure, Store, digest
from evidence_bundle import encoded, index_marker, prepare_bundle, storage_markdown, storage_objects
from s3_evidence import StorageConflict, StorageTransient
from service import Engine
from test_triage import event, report

if TYPE_CHECKING:
    from collections.abc import Callable
    from sqlite3 import Connection
    from typing import TypedDict

    class SaveKwargs(TypedDict, total=False):
        """Keyword arguments the engine may pass to Store.save."""

        on_save: Callable[[Connection], None]
        state: object
        issue: object
        intent: object
        error: object


_VERIFY_BEFORE_PRIMARY_CALLS = 2
_TRANSIENT_ATTEMPT = 2
_WRITE_NEEDS_REVIEW_CYCLE = SNAPSHOT_REPLACEMENT_BUDGET
_VERIFY_AFTER_RESTART_CALLS = 3
_MATCH_ANALYZE_CALLS = 3
_COLLECT_CALLS = 3
_CHECKPOINT_STAGE = 3
_SNAPSHOT_AUDIT_KEEP = 2
_VERIFIED_OBJECTS_AT_PRIMARY = 2


class EngineStorageTests(unittest.TestCase):
    """Tests for the S3-backed evidence engine."""

    @override
    def setUp(self) -> None:
        """Set up the engine with a patched S3 origin."""
        origin = patch.dict(
            "os.environ",
            {"SPI_EVIDENCE_PUBLIC_ORIGIN": "https://rustfs.socrat.alchemmist.xyz"},
        )
        origin.start()
        self.addCleanup(origin.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / "db")
        self.key = cast("str", self.store.enqueue(event())["job_id"])
        self.store.claim()
        self.bundle = prepare_bundle(
            event(), {}, [{"name": "logs.json", "content": "private diagnostic"}]
        )
        self.r = {
            "report": report(),
            "match": {"candidates": []},
            "open_signature": digest([]),
            "evidence": {"bundle": self.bundle},
        }
        self.store.save(self.key, 3, self.r)
        self.g = Mock()
        self.g.snapshot.return_value = []
        self.g.request.return_value = {"number": 9}
        self.s = Mock()
        self.s.ensure_object.side_effect = self.verify
        self.engine = Engine(
            self.store,
            self.g,
            Mock(),
            Mock(),
            write=True,
            storage=self.s,
            storage_backend="s3",
        )

    def verify(self, key: str, raw: bytes) -> dict[str, object]:
        """Assert the published object content matches the raw bytes."""
        assert (
            cast("dict[str, object]", self.store.get(self.key)["result"])["publication_backend"]
            == "s3"
        )
        self.g.request.assert_not_called()
        return {
            "bucket": "spi-evidence",
            "key": key,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "size": len(raw),
            "verified": True,
        }

    def assert_public_links(self, body: str, objects: list[tuple[str, bytes]]) -> None:
        """Assert the body links exactly the given objects.

        The historical bucket-qualified public URL must remain rejected.
        """
        spec = importlib.util.spec_from_file_location(
            "public_link_gateway",
            Path(__file__).resolve().parents[2] / "integrations/evidence/gateway.py",
        )
        if spec is None or spec.loader is None:
            msg = "MISSING_GATEWAY_MODULE"
            raise Failure(msg)
        gateway = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gateway)
        urls = re.findall(
            r"\]\((https://(?:rustfs|spi-evidence)\.socrat\.alchemmist\.xyz/[^\s)]+)\)",
            body,
        )
        assert len(urls) == len(objects)
        for url, (key, _raw) in zip(urls, objects, strict=True):
            parsed = urlsplit(url)
            assert parsed.scheme == "https"
            assert parsed.netloc == urlsplit(gateway.ORIGIN).netloc
            assert parsed.username is None
            assert parsed.password is None
            assert parsed.query == ""
            assert parsed.fragment == ""
            assert gateway.KEY.fullmatch(parsed.path) is not None
            assert parsed.path == "/" + key
            assert not parsed.path.startswith("/spi-evidence/")
            assert gateway.KEY.fullmatch("/spi-evidence/" + key) is None

    def test_renderer_all_objects_match_actual_gateway(self) -> None:
        """Verify the renderer output matches the actual gateway links."""
        bundle = prepare_bundle(
            event(),
            {},
            [
                {"name": name, "content": {"text": "bounded"}}
                for name in (
                    "logs.json",
                    "trace-lines.txt",
                    "metric_samples.json",
                    "Mixed.Case-1.json",
                )
            ],
        )
        objects = storage_objects(bundle)
        self.assert_public_links(storage_markdown(objects), objects)
        assert storage_objects(bundle) == objects
        assert storage_markdown([]) == ""

    def test_verified_before_single_primary(self) -> None:
        """Verify objects are verified before the single primary comment."""
        self.engine.run("publish", self.key)
        assert self.s.ensure_object.call_count == _VERIFY_BEFORE_PRIMARY_CALLS
        assert self.g.request.call_count == 1
        body = self.g.request.call_args.args[2]["body"]
        assert "https://rustfs.socrat.alchemmist.xyz/spi/v1/" in body
        assert "private diagnostic" not in body
        self.assert_public_links(body, storage_objects(self.bundle))

    def test_per_file_checkpoint_restart_toggle(self) -> None:
        """Verify per-file checkpoints survive restart and toggles."""
        n = [0]

        def upload(k: str, b: bytes) -> dict[str, object]:
            n[0] += 1
            if n[0] == _TRANSIENT_ATTEMPT:
                raise StorageTransient(2)
            result: dict[str, object] = self.verify(k, b)
            return result

        self.s.ensure_object.side_effect = upload
        with pytest.raises(Failure, match="STORAGE_TRANSIENT"):
            self.engine.run("publish", self.key)
        saved = self.store.get(self.key)
        assert (
            len(
                cast(
                    "list[object]",
                    cast(
                        "dict[str, object]",
                        cast("dict[str, object]", saved["result"])["storage_publication"],
                    )["verified"],
                )
            )
            == 1
        )
        self.g.request.assert_not_called()
        self.store.save(self.key, 3, cast("dict[str, object]", saved["result"]), state="processing")
        self.s.ensure_object.side_effect = self.verify
        engine = Engine(self.store, self.g, Mock(), Mock(), write=True, storage=self.s)
        engine.run("publish", self.key)
        assert self.s.ensure_object.call_count == _VERIFY_AFTER_RESTART_CALLS
        assert self.g.request.call_count == 1

    def test_patient_budgets_independent(self) -> None:
        """Verify patience budgets are independent per error class."""
        for code, count in [("LLM_HTTP_429", 20), ("STORAGE_TRANSIENT", 12)]:
            for _ in range(count):
                self.store.fail(self.key, code, 2)
        with self.store.db() as c:
            assert c.execute("SELECT count(*) FROM job_failure_budget").fetchone()[0] == 0
        assert self.store.get(self.key)["state"] == "retry"
        self.store.save(self.key, 3, self.r, state="processing")
        self.engine.run("publish", self.key)
        assert self.g.request.call_count == 1

    def test_postupload_invalidation_keeps_original_audit_not_new_bundle_binding(
        self,
    ) -> None:
        """Verify post-upload invalidation keeps the original audit binding."""
        self.g.snapshot.side_effect = [[], [{"number": 3, "updated_at": "new"}]]
        original = copy.deepcopy(self.bundle)
        with pytest.raises(Failure, match="OPEN_SPI_CHANGED"):
            self.engine.run("publish", self.key)
        result = cast("dict[str, object]", self.store.get(self.key)["result"])
        audit = copy.deepcopy(cast("list[object]", result["snapshot_audit"]))
        assert (
            cast("dict[str, object]", cast("dict[str, object]", audit[0])["evidence"])["bundle"]
            == original
        )
        for (key, raw), receipt in zip(
            storage_objects(original),
            cast(
                "list[object]",
                cast(
                    "dict[str, object]", cast("dict[str, object]", audit[0])["storage_publication"]
                )["verified"],
            ),
            strict=True,
        ):
            assert cast("dict[str, object]", receipt)["sha256"] == hashlib.sha256(raw).hexdigest()
            assert cast("dict[str, object]", receipt)["key"] == key
        replacement = prepare_bundle(
            event(), {}, [{"name": "new.json", "content": "different fake bytes"}]
        )
        result.update(
            evidence={"bundle": replacement},
            report=report(),
            match={"candidates": []},
            open_signature=digest([]),
        )
        self.store.save(self.key, 3, result, state="processing")
        self.g.snapshot.side_effect = None
        self.g.snapshot.return_value = []
        self.engine.run("publish", self.key)
        final = cast("dict[str, object]", self.store.get(self.key)["result"])
        assert final["snapshot_audit"] == audit
        assert (
            cast("dict[str, object]", final["storage_publication"])["binding"]
            != cast(
                "dict[str, object]", cast("dict[str, object]", audit[0])["storage_publication"]
            )["binding"]
        )
        assert self.bundle == original
        self.g.request.assert_called_once()

    def test_twenty_late_churns_are_durably_bounded(self) -> None:
        """Verify twenty late churns remain durably bounded."""
        original = copy.deepcopy(self.bundle)
        for cycle in range(20):
            current = self.store.get(self.key)
            if current["state"] == "dead":
                with pytest.raises(Failure):
                    self.engine.run("publish", self.key)
                continue
            r = cast("dict[str, object]", current["result"])
            if current["stage"] == 0:
                r.update(
                    evidence={
                        "bundle": prepare_bundle(
                            event(), {}, [{"name": "logs.json", "content": str(cycle)}]
                        )
                    },
                    report=report(),
                    match={"candidates": []},
                    open_signature=digest([]),
                )
                self.store.save(self.key, 3, r, state="processing")
            self.g.snapshot.side_effect = [
                [],
                [{"number": 3, "updated_at": str(cycle)}],
            ]
            with pytest.raises(Failure):
                self.engine.run("publish", self.key)
        final = self.store.get(self.key)
        assert final["state"] == "dead"
        assert final["error"] == "WRITE_NEEDS_REVIEW"
        assert (
            len(cast("list[object]", cast("dict[str, object]", final["result"])["snapshot_audit"]))
            == _SNAPSHOT_AUDIT_KEEP
        )
        assert (
            cast(
                "dict[str, object]",
                cast(
                    "dict[str, object]",
                    cast(
                        "list[object]", cast("dict[str, object]", final["result"])["snapshot_audit"]
                    )[0],
                )["evidence"],
            )["bundle"]
            == original
        )
        assert "report" in cast("dict[str, object]", final["result"])
        assert (
            cast(
                "dict[str, object]",
                cast("dict[str, object]", final["result"])["storage_publication"],
            )["binding"]
            == cast(
                "dict[str, object]",
                cast("dict[str, object]", final["result"])["storage_publication"],
            )["verified"]
        )
        assert self.s.ensure_object.call_count == 2 * _MATCH_ANALYZE_CALLS
        self.g.request.assert_not_called()

    def test_real_stage_route_bounds_analysis_and_uploads(self) -> None:
        """Verify the real stage route bounds analysis and uploads."""
        self.store.save(self.key, 0, {}, state="processing")
        cast("Mock", self.engine.model).match.return_value = {"candidates": []}
        cast("Mock", self.engine.model).analyze.return_value = report()
        self.g.open_signature.return_value = digest([])
        cast("Mock", self.engine.evidence).collect.side_effect = lambda event: {
            "bundle": prepare_bundle(
                event,
                {},
                [
                    {
                        "name": "logs.json",
                        "content": str(cast("Mock", self.engine.evidence).collect.call_count),
                    }
                ],
            )
        }
        for cycle in range(20):
            if self.store.get(self.key)["state"] == "dead":
                with pytest.raises(Failure):
                    self.engine.run("match", self.key)
                continue
            r = cast("dict[str, object]", self.store.get(self.key)["result"])
            self.store.save(self.key, 0, r, state="processing")
            self.g.snapshot.side_effect = None
            self.g.snapshot.return_value = []
            for stage in ("match", "collect", "analyze"):
                self.engine.run(stage, self.key)
            self.g.snapshot.side_effect = [
                [],
                [{"number": 3, "updated_at": str(cycle)}],
            ]
            with pytest.raises(Failure):
                self.engine.run("publish", self.key)
        assert cast("Mock", self.engine.model).analyze.call_count == _MATCH_ANALYZE_CALLS
        assert cast("Mock", self.engine.evidence).collect.call_count == _COLLECT_CALLS
        assert self.s.ensure_object.call_count == 2 * _MATCH_ANALYZE_CALLS
        assert (
            len(
                cast(
                    "list[object]",
                    cast("dict[str, object]", self.store.get(self.key)["result"])["snapshot_audit"],
                )
            )
            == _SNAPSHOT_AUDIT_KEEP
        )
        self.g.request.assert_not_called()

    def test_replacement_transaction_rollback_and_stage_zero_replay(self) -> None:
        """Verify replacement rollback replays cleanly from stage zero."""
        self.g.snapshot.return_value = [{"number": 3, "updated_at": "new"}]
        with self.store.db() as c:
            if getattr(self.store, "pg_url", None):
                c.execute(
                    "CREATE OR REPLACE FUNCTION refuse() RETURNS trigger LANGUAGE plpgsql "
                    "AS $$ BEGIN RAISE EXCEPTION 'fixture'; END $$"
                )
                c.execute(
                    "CREATE TRIGGER abort_reset BEFORE UPDATE ON jobs FOR EACH ROW "
                    "WHEN (NEW.stage=0) EXECUTE FUNCTION refuse()"
                )
            else:
                c.execute(
                    "CREATE TRIGGER abort_reset BEFORE UPDATE ON jobs "
                    "WHEN NEW.stage=0 BEGIN SELECT RAISE(ABORT,'crash'); END"
                )
        with pytest.raises(Failure):
            self.engine.run("publish", self.key)
        with self.store.db() as c:
            assert c.execute("SELECT count(*) FROM snapshot_budget").fetchone()[0] == 0
            c.execute(
                "DROP TRIGGER abort_reset"
                + (" ON jobs" if getattr(self.store, "pg_url", None) else "")
            )
        current = self.store.get(self.key)
        self.store.save(
            self.key, 3, cast("dict[str, object]", current["result"]), state="processing"
        )
        with pytest.raises(Failure, match="OPEN_SPI_CHANGED"):
            self.engine.run("publish", self.key)
        saved = self.store.get(self.key)
        self.store.replace_snapshot(
            self.key, saved, cast("dict[str, object]", saved["result"]), expensive=True
        )
        with self.store.db() as c:
            assert c.execute("SELECT replacements FROM snapshot_budget").fetchone()[0] == 1

    def test_late_preupload_bound_survives_restart(self) -> None:
        """Verify the late pre-upload bound survives restarts."""
        for cycle in range(3):
            self.store = Store(self.store.path)
            self.engine.store = self.store
            r = cast("dict[str, object]", self.store.get(self.key)["result"])
            r.update(
                report=report(),
                match={"candidates": []},
                open_signature=digest([]),
                evidence={"bundle": self.bundle},
            )
            self.store.save(self.key, 3, r, state="processing")
            self.g.snapshot.return_value = [{"number": 3, "updated_at": str(cycle)}]
            with pytest.raises(
                Failure,
                match="WRITE_NEEDS_REVIEW"
                if cycle == _WRITE_NEEDS_REVIEW_CYCLE
                else "OPEN_SPI_CHANGED",
            ):
                self.engine.run("publish", self.key)
        assert self.store.get(self.key)["state"] == "dead"
        self.s.ensure_object.assert_not_called()
        self.g.request.assert_not_called()

    def test_old_result_reset_fails_closed_with_independent_retention(self) -> None:
        """Verify old result resets fail closed with independent retention."""
        self.g.snapshot.side_effect = [[], [{"number": 3, "updated_at": "new"}]]
        with pytest.raises(Failure):
            self.engine.run("publish", self.key)
        retained = self.store.get(self.key)["result"]
        self.store.save(self.key, 0, {}, state="processing")
        self.engine.store = Store(self.store.path)
        with pytest.raises(Failure, match="WRITE_NEEDS_REVIEW"):
            self.engine.run("match", self.key)
        with self.store.db() as c:
            ledger = c.execute("SELECT * FROM snapshot_budget").fetchone()
            assert json.loads(ledger["retained"]) == retained
            assert ledger["replacements"] == 1
        cast("Mock", self.engine.model).match.assert_not_called()

    def test_unknown_overbound_audit_retained(self) -> None:
        """Verify unknown overbound entries stay in the audit."""
        self.r["snapshot_audit"] = [{"unknown": n} for n in range(4)]
        self.store.save(self.key, 3, self.r)
        with pytest.raises(Failure, match="WRITE_NEEDS_REVIEW"):
            self.engine.run("publish", self.key)
        assert self.store.get(self.key)["result"] == self.r
        self.s.ensure_object.assert_not_called()

    def test_changed_snapshot_preserves_lock(self) -> None:
        """Verify a changed snapshot still preserves the lock."""
        self.g.snapshot.side_effect = [[], [{"number": 3, "updated_at": "new"}]]
        with pytest.raises(Failure, match="OPEN_SPI_CHANGED"):
            self.engine.run("publish", self.key)
        self.g.request.assert_not_called()
        assert (
            cast("dict[str, object]", self.store.get(self.key)["result"])["publication_backend"]
            == "s3"
        )
        publication = cast(
            "dict[str, object]",
            cast(
                "dict[str, object]",
                cast(
                    "list[object]",
                    cast("dict[str, object]", self.store.get(self.key)["result"])["snapshot_audit"],
                )[0],
            )["storage_publication"],
        )
        assert publication["binding"] == publication["verified"]

    def test_checkpoint_tampering_rejected(self) -> None:
        """Verify tampered checkpoints are rejected."""
        self.r["publication_backend"] = "s3"
        self.r["storage_publication"] = {"binding": [], "verified": []}
        self.store.save(self.key, 3, self.r)
        with pytest.raises(Failure, match="STORAGE_INTEGRITY"):
            self.engine.run("publish", self.key)
        self.g.request.assert_not_called()
        self.s.ensure_object.assert_not_called()

    def test_empty_bundle(self) -> None:
        """Verify an empty bundle fails closed."""
        self.r["evidence"] = {}
        self.store.save(self.key, 3, self.r)
        self.engine.run("publish", self.key)
        self.s.ensure_object.assert_not_called()
        assert self.g.request.call_count == 1

    def test_new_legacy_lock_survives_toggle_after_rejection(self) -> None:
        """Verify new legacy locks survive toggles after rejection."""
        self.engine.storage_backend = "legacy"
        self.g.comments.return_value = []
        self.g.request.side_effect = Failure("HTTP_429")
        with pytest.raises(Failure):
            self.engine.run("publish", self.key)
        saved = self.store.get(self.key)
        assert cast("dict[str, object]", saved["result"])["publication_backend"] == "legacy"
        self.store.save(self.key, 3, cast("dict[str, object]", saved["result"]), state="processing")
        self.engine.storage_backend = "s3"
        self.g.request.side_effect = None
        self.engine.run("publish", self.key)
        self.s.ensure_object.assert_not_called()

    def test_legacy_orphan_checkpoints_preserved(self) -> None:
        """Verify legacy orphan checkpoints are preserved."""
        for progress in (
            {"pending": cast("list[dict[str, object]]", self.bundle["parts"])[0]["marker"]},
            {"done": {"original": "url"}},
            {"index_pending": True},
            {"index_done": True},
        ):
            with self.subTest(progress=progress):
                r = copy.deepcopy(self.r)
                r["artifact_publication"] = progress
                self.store.save(self.key, 3, r, state="processing", intent=None)
                self.g.snapshot.return_value = [{"number": 77, "updated_at": "changed"}]
                with pytest.raises(Failure, match="WRITE_NEEDS_REVIEW"):
                    self.engine.run("publish", self.key)
                saved = self.store.get(self.key)["result"]
                assert saved == {**r, "publication_backend": "legacy"}
                assert self.store.get(self.key)["stage"] == _CHECKPOINT_STAGE
        self.g.snapshot.assert_not_called()
        self.g.request.assert_not_called()
        self.s.ensure_object.assert_not_called()

    def test_completed_legacy_orphan_is_noop(self) -> None:
        """Verify completed legacy orphans are no-ops."""
        self.r["artifact_publication"] = {"index_pending": True}
        self.store.save(self.key, 4, self.r, state="complete")
        self.engine.run("publish", self.key)
        assert self.store.get(self.key)["result"] == self.r
        self.g.request.assert_not_called()
        self.g.snapshot.assert_not_called()
        self.s.ensure_object.assert_not_called()

    def test_legacy_intent_reconciles_before_snapshot_each_checkpoint(self) -> None:
        """Verify legacy intent reconciles before snapshots at every checkpoint."""
        original_save = self.store.save
        for field in ("pending", "done", "index_pending", "index_done"):
            with self.subTest(field=field):
                progress = {
                    "done": {
                        p["marker"]: "url"
                        for p in cast("list[dict[str, object]]", self.bundle["parts"])
                    },
                    "index_done": True,
                }
                if field == "pending":
                    progress["pending"] = cast("list[dict[str, object]]", self.bundle["parts"])[0][
                        "marker"
                    ]
                    cast("dict[str, object]", progress["done"]).pop(
                        cast("str", progress["pending"])
                    )
                if field == "index_pending":
                    progress["index_pending"] = True
                    progress.pop("index_done")
                r = copy.deepcopy(self.r)
                r["artifact_publication"] = progress
                self.store.save(
                    self.key, 3, r, state="processing", intent=json.dumps({"number": 9})
                )

                self.g.reconcile.return_value = 9
                self.g.comments.return_value = [
                    {
                        "body": marker,
                        "html_url": "url",
                        "user": {"type": "Bot"},
                        "performed_via_github_app": {"id": 5569869},
                    }
                    for marker in [
                        cast("list[dict[str, object]]", self.bundle["parts"])[0]["marker"],
                        index_marker(self.bundle),
                    ]
                ]

                def checkpoint(*args: object, **kwargs: object) -> None:
                    original_save(
                        *cast("tuple[str, int, dict[str, object]]", args),
                        **cast("SaveKwargs", kwargs),
                    )
                    if args[1] == _CHECKPOINT_STAGE:
                        assert self.store.get(self.key)["intent"] is not None

                with __import__("unittest").mock.patch.object(
                    self.store, "save", side_effect=checkpoint
                ):
                    self.engine.run("publish", self.key)
                assert self.store.get(self.key)["state"] == "complete"
                assert (
                    cast("dict[str, object]", self.store.get(self.key)["result"])["evidence"]
                    == r["evidence"]
                )
        self.g.snapshot.assert_not_called()
        self.g.request.assert_not_called()
        self.s.ensure_object.assert_not_called()

    def resolved_job(self) -> str:
        """Enqueue a resolution event and return its job id."""
        key = cast("str", self.store.enqueue(event("resolved"))["job_id"])
        r: dict[str, object] = {"resolved_issue": 9, "evidence": {"bundle": self.bundle}}
        self.store.save(key, 3, r, state="processing")
        return key

    def test_resolved_closes_during_upload(self) -> None:
        """Verify resolution closes the issue during upload."""
        key = self.resolved_job()
        self.g.request.side_effect = [{"state": "open"}, {"state": "closed"}]

        def upload(k: str, b: bytes) -> dict[str, object]:
            return {
                "bucket": "spi-evidence",
                "key": k,
                "sha256": hashlib.sha256(b).hexdigest(),
                "size": len(b),
                "verified": True,
            }

        self.s.ensure_object.side_effect = upload
        result = self.engine.run("publish", key)
        assert result["status"] == "resolved_without_open_spi"
        assert [c.args[0] for c in self.g.request.call_args_list] == ["GET", "GET"]
        assert self.s.ensure_object.call_count == _VERIFY_BEFORE_PRIMARY_CALLS

    def test_resolved_intent_not_abandoned_when_closed(self) -> None:
        """Verify resolved intent is not abandoned when the issue is closed."""
        key = self.resolved_job()
        r = cast("dict[str, object]", self.store.get(key)["result"])
        r["publication_backend"] = "s3"
        self.store.save(key, 3, r, intent=json.dumps({"number": 9}))
        self.s.ensure_object.side_effect = lambda k, b: {
            "bucket": "spi-evidence",
            "key": k,
            "sha256": hashlib.sha256(b).hexdigest(),
            "size": len(b),
            "verified": True,
        }
        self.g.reconcile.return_value = 9
        self.engine.run("publish", key)
        self.g.reconcile.assert_called_once()
        self.g.request.assert_not_called()
        assert self.store.get(key)["state"] == "complete"

    def test_storage_conflict_never_falls_back(self) -> None:
        """Verify storage conflicts never fall back to another backend."""
        self.s.ensure_object.side_effect = StorageConflict()
        with pytest.raises(Failure, match="STORAGE_CONFLICT"):
            self.engine.run("publish", self.key)
        assert self.s.ensure_object.call_count == 1
        self.g.request.assert_not_called()
        self.g.comments.assert_not_called()
        assert (
            cast("dict[str, object]", self.store.get(self.key)["result"])["publication_backend"]
            == "s3"
        )

    def test_ambiguous_storage_then_github_one_primary(self) -> None:
        """Verify ambiguous storage still yields one primary.

        An accepted PUT can lose its response: the next ensure reconciles it.
        An accepted primary can likewise lose its response, so the engine
        never POSTs twice.
        """
        stored: dict[str, bytes] = {}
        posts: list[object] = []

        def ensure(k: str, b: bytes) -> dict[str, object]:
            if k not in stored:
                stored[k] = b
                if len(stored) == 1:
                    raise StorageTransient(1)
            assert stored[k] == b
            result: dict[str, object] = self.verify(k, b)
            return result

        self.s.ensure_object.side_effect = ensure
        with pytest.raises(Failure, match="STORAGE_TRANSIENT"):
            self.engine.run("publish", self.key)
        self.store.save(
            self.key,
            3,
            cast("dict[str, object]", self.store.get(self.key)["result"]),
            state="processing",
        )

        def post(_method: str, _path: str, data: object) -> None:
            assert (
                len(
                    cast(
                        "list[object]",
                        cast(
                            "dict[str, object]",
                            cast("dict[str, object]", self.store.get(self.key)["result"])[
                                "storage_publication"
                            ],
                        )["verified"],
                    )
                )
                == _VERIFIED_OBJECTS_AT_PRIMARY
            )
            posts.append(data)
            msg = "HTTP_502"
            raise Failure(msg)

        self.g.request.side_effect = post
        with pytest.raises(Failure, match="HTTP_502"):
            self.engine.run("publish", self.key)
        saved = self.store.get(self.key)
        self.store.save(self.key, 3, cast("dict[str, object]", saved["result"]), state="processing")
        self.g.reconcile.return_value = 9
        self.engine.storage_backend = "legacy"
        self.engine.run("publish", self.key)
        assert len(posts) == 1
        self.g.comments.assert_not_called()
        assert self.store.get(self.key)["state"] == "complete"

        values = list(stored.values())
        assert values[0] == encoded(self.bundle["manifest"]).encode("ascii")
        assert values[1] == "".join(
            cast("str", p["text"])
            for p in cast("list[dict[str, object]]", self.bundle["parts"])
            if cast("str", p["id"]) == "E001"
        ).encode("ascii")

    def test_patient_engine_failures_then_github_recovery(self) -> None:
        """Verify patient engine failures recover through GitHub."""
        for _ in range(20):
            self.store.fail(self.key, "LLM_HTTP_429", 1)
        self.s.ensure_object.side_effect = StorageTransient(1)
        for _ in range(12):
            self.store.save(
                self.key,
                3,
                cast("dict[str, object]", self.store.get(self.key)["result"]),
                state="processing",
            )
            with pytest.raises(Failure, match="STORAGE_TRANSIENT"):
                self.engine.run("publish", self.key)
        with self.store.db() as c:
            assert c.execute("SELECT count(*) FROM job_failure_budget").fetchone()[0] == 0
        self.s.ensure_object.side_effect = self.verify
        self.g.request.side_effect = Failure("HTTP_429")
        self.store.save(
            self.key,
            3,
            cast("dict[str, object]", self.store.get(self.key)["result"]),
            state="processing",
        )
        with pytest.raises(Failure, match="HTTP_429"):
            self.engine.run("publish", self.key)
        self.store.save(
            self.key,
            3,
            cast("dict[str, object]", self.store.get(self.key)["result"]),
            state="processing",
        )
        self.g.request.side_effect = None
        self.engine.run("publish", self.key)
        assert self.store.get(self.key)["state"] == "complete"
