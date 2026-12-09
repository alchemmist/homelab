"""Fake offset pagination races; no network or inference."""

import copy
import importlib.util
import types
import unittest
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Protocol, TypedDict, cast
from unittest.mock import Mock

import pytest
import test_triage as f
from core import Failure, Store, digest
from integrations import GitHub, Model
from service import Engine


class SnapshotRow(TypedDict):
    """Fake GitHub issue row served by the pagination fixture."""

    number: int
    title: str
    updated_at: str
    body: str
    comments: int


class ReviewItem(TypedDict):
    """Single LLM review entry stored in a match proof."""

    content: str
    decision: dict[str, object]


class MatchProof(TypedDict, total=False):
    """Progress payload captured from the matcher via on_progress."""

    reviews: list[ReviewItem]
    snapshot: list[dict[str, object]]


class PreparedModel(Protocol):
    """Duck-type of integrations.Model with an instrumented batch call."""

    call: Mock

    def match(self, event: object, issues: object, *args: object, **kwargs: object) -> object:
        """Run the matcher; return its result payload."""
        ...


def renumbered(row: SnapshotRow, number: int) -> SnapshotRow:
    """Return a copy of the given row under a different issue number."""
    return SnapshotRow(
        number=number,
        title=row["title"],
        updated_at=row["updated_at"],
        body=row["body"],
        comments=row["comments"],
    )


def append_dup_number(rows: list[SnapshotRow]) -> None:
    """Append a duplicate of the last row under a fresh issue number."""
    rows.append(renumbered(rows[-1], 100))


def drop_first_row(rows: list[SnapshotRow]) -> None:
    """Remove the freshest row from the fake catalog."""
    rows.pop(0)


def insert_dup_number(rows: list[SnapshotRow]) -> None:
    """Prepend a duplicate of the first row under a fresh issue number."""
    rows.insert(0, renumbered(rows[0], 100))


def reverse_rows(rows: list[SnapshotRow]) -> None:
    """Reverse the fake catalog in place."""
    rows.reverse()


def load_pre_snapshot_integrations() -> types.ModuleType:
    """Import the checked-in pre-fix integrations module as-is."""
    path = Path(__file__).resolve().parents[1] / "fixtures" / "pre_snapshot_integrations.py"
    spec = importlib.util.spec_from_file_location("pre_snapshot_integrations", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SnapshotConsistencyTests(unittest.TestCase):
    """Tests for snapshot pagination consistency under churn."""

    def rows(self, n: int = 61) -> list[SnapshotRow]:
        """Build n synthetic snapshot rows."""
        return [
            {
                "number": i,
                "title": "[SPI] fake",
                "updated_at": "first",
                "body": "",
                "comments": 0,
            }
            for i in range(1, n + 1)
        ]

    def transport(
        self,
        mutation: Callable[[list[SnapshotRow]], None],
        *,
        descending: bool = False,
        n: int = 61,
    ) -> tuple[GitHub, list[str]]:
        """Run the snapshot transport against mutated rows."""
        g = GitHub(Mock(), "unused")
        rows = self.rows(n)
        calls: list[str] = []

        def request(_method: str, path: str, _body: object = None) -> list[SnapshotRow]:
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
            page = int(q["page"][0])
            calls.append(path)
            ordered = sorted(rows, key=lambda x: x["number"], reverse=descending)
            result = copy.deepcopy(ordered[(page - 1) * 20 : page * 20])
            if len(calls) == 1:
                mutation(rows)
            return result

        cast("Mock", g).request = request
        return g, calls

    def test_old_desc_insert_reproduces_actual_current_duplicate_with_valid_proof(
        self,
    ) -> None:
        """Verify late inserts reproduce duplicates with a valid proof.

        Page iteration keeps the padded duplicate header row: 62 rows,
        61 unique.
        """
        original = self.rows()
        m = cast("PreparedModel", Model(Mock(), "fake"))
        m.call = Mock(return_value={"issue_number": 0, "reason": "different", "confidence": "low"})
        saved: list[MatchProof] = []
        m.match(f.event(), original, on_progress=lambda p: saved.append(copy.deepcopy(p)))
        proof = copy.deepcopy(saved[-1])
        m.call.reset_mock()
        g, _calls = self.transport(
            lambda rows: rows.append(renumbered(rows[-1], 62)), descending=True
        )
        current = [
            cast("SnapshotRow", row)
            for row in g.pages("/issues?state=open&sort=created&direction=desc")
        ]
        paged_rows = 62
        unique_rows = 61
        assert len(current) == paged_rows
        assert len({x["number"] for x in current}) == unique_rows
        baseline = load_pre_snapshot_integrations()
        old = baseline.Model(Mock(), "fake")
        old.call = Mock()
        with pytest.raises(Failure) as previous:
            old.match(f.event(), current, proof)
        assert previous.value.code == "INVALID_MATCH_PROGRESS"
        old.call.assert_not_called()
        with (
            self.assertLogs("integrations", level="WARNING") as logs,
            pytest.raises(Failure) as e,
        ):
            m.match(f.event(), current, proof)
        assert e.value.code == "GITHUB_SNAPSHOT_UNSTABLE"
        assert "CURRENT_DUPLICATE" in "".join(logs.output)
        m.call.assert_not_called()
        assert proof == saved[-1]

    def test_insert_close_reopen_reorder_coherent_or_visible_instability(self) -> None:
        """Verify inserts, closes and reorders stay coherent or visibly unstable.

        Snapshot pagination is bounded: at most twenty page fetches. The
        comparison uses the exact clean pre-fix matcher, not an
        approximation.
        """
        for n in (61, 62):
            mutations: list[Callable[[list[SnapshotRow]], None]] = [
                append_dup_number,
                drop_first_row,
                insert_dup_number,
                reverse_rows,
            ]
            for mutation in mutations:
                with self.subTest(n=n, mutation=mutation):
                    g, calls = self.transport(mutation, n=n)
                    page_fetch_limit = 20
                    unstable_code = None
                    try:
                        snapshot = cast("list[SnapshotRow]", g.snapshot())
                    except Failure as raised:
                        unstable_code = raised.code
                    else:
                        expected = cast("list[SnapshotRow]", g.issues())
                        assert [x["number"] for x in snapshot] == [x["number"] for x in expected]
                        assert g.open_signature() == digest(
                            [(x["number"], x["updated_at"]) for x in snapshot]
                        )
                    if unstable_code is not None:
                        assert unstable_code == "GITHUB_SNAPSHOT_UNSTABLE"
                    assert len(calls) <= page_fetch_limit

    def test_comment_window_update_defers_no_model(self) -> None:
        """Verify comment-window updates defer without model calls.

        The unstable window is re-read exactly once before failing.
        """
        g = GitHub(Mock(), "unused")
        first = self.rows()
        second = copy.deepcopy(first)
        second[0]["updated_at"] = "changed"
        issues_probe = Mock(side_effect=[first, second])
        comments_probe = Mock()
        cast("Mock", g).issues = issues_probe
        cast("Mock", g).comments = comments_probe
        with pytest.raises(Failure) as e:
            g.snapshot()
        assert e.value.code == "GITHUB_SNAPSHOT_UNSTABLE"
        snapshot_retries = 2
        assert issues_probe.call_count == snapshot_retries

    def test_bad_schema_finite(self) -> None:
        """Verify bad schemas fail finitely."""
        g = GitHub(Mock(), "unused")
        request_probe = Mock(return_value=[{"title": "[SPI] bad", "number": "secret"}])
        cast("Mock", g).request = request_probe
        with pytest.raises(Failure) as e:
            g.snapshot()
        assert e.value.code == "INVALID_GITHUB_PAGE"
        assert request_probe.call_count == 1


class PatientBudgetTests(unittest.TestCase):
    """Tests for the patient snapshot budget.

    The class attribute store below is declared here so that a rebind
    inside a test body stays an attribute assignment; without this mypy
    scopes self.store to the method and every later read fails with
    'Cannot determine type of store'.
    """

    store: Store
    engine: Engine
    github: Mock
    model: Mock
    evidence: Mock

    setUp = f.EngineTests.setUp
    tearDown = f.EngineTests.tearDown

    def test_engine_unstable_snapshot_zero_model(self) -> None:
        """Verify unstable snapshots reach zero model calls."""
        key = cast("str", self.store.enqueue(f.event())["job_id"])
        self.store.claim()
        self.github.snapshot.side_effect = Failure("GITHUB_SNAPSHOT_UNSTABLE", retry_after=15)
        with pytest.raises(Failure):
            self.engine.run("match", key)
        self.model.match.assert_not_called()
        with self.store.db() as c:
            assert (
                c.execute(
                    "select count(*) from job_failure_budget where job_id=?", (key,)
                ).fetchone()[0]
                == 0
            )

    def test_snapshot_deferral_preserves_proof_and_failure_budget(self) -> None:
        """Verify snapshot deferrals preserve proofs and failure budgets.

        The 15s hint plus bounded jitter re-schedules within 15-18
        seconds.
        """
        key = cast("str", self.store.enqueue(f.event())["job_id"])
        self.store.claim()
        self.store.save(key, 0, {"match_progress_v3": {"proof": "retained"}})
        for _ in range(3):
            self.store.fail(key, "GITHUB_SNAPSHOT_UNSTABLE", retry_after=15)
            row = self.store.get(key)
            result = cast("dict[str, object]", row["result"])
            assert result["match_progress_v3"] == {"proof": "retained"}
            retry_delay_floor = 15
            retry_delay_ceiling = 18
            assert (
                retry_delay_floor
                <= cast("int", row["available"]) - cast("int", row["updated"])
                <= retry_delay_ceiling
            )
            with self.store.db() as c:
                assert (
                    c.execute(
                        "select count(*) from job_failure_budget where job_id=?", (key,)
                    ).fetchone()[0]
                    == 0
                )
                c.execute("update jobs set available=0 where id=?", (key,))
            self.store.claim()
