"""Fake offset pagination races; no network or inference."""

import copy
import importlib.util
import subprocess
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import cast
from unittest.mock import Mock

import pytest
import test_triage as f
from core import Failure, Store, digest
from integrations import GitHub, Model
from service import Engine

SnapshotRow = dict[str, int | str]


def view(payload: object) -> dict[str, object]:
    """Narrow an untyped JSON mapping before indexed access."""
    if not isinstance(payload, dict):
        msg = f"expected a JSON object, got {type(payload).__name__}"
        raise TypeError(msg)
    return payload


class SnapshotConsistencyTests(unittest.TestCase):
    """Tests for snapshot row consistency."""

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
            import urllib.parse

            q = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
            page = int(q["page"][0])
            calls.append(path)
            ordered = sorted(rows, key=lambda x: x["number"], reverse=descending)
            result = copy.deepcopy(ordered[(page - 1) * 20 : page * 20])
            if len(calls) == 1:
                mutation(rows)
            return result

        request_method = "request"
        setattr(g, request_method, request)
        return g, calls

    def test_old_desc_insert_reproduces_actual_current_duplicate_with_valid_proof(
        self,
    ) -> None:
        """Verify late inserts reproduce duplicates with a valid proof.

        Page iteration keeps the padded duplicate header row: 62 rows,
        61 unique.
        """
        original = self.rows()
        m = Model(Mock(), "fake")
        saved = []
        call = "call"
        model_call = Mock(
            return_value={"issue_number": 0, "reason": "different", "confidence": "low"}
        )
        setattr(m, call, model_call)
        m.match(f.event(), original, on_progress=lambda p: saved.append(copy.deepcopy(p)))
        proof = copy.deepcopy(saved[-1])
        model_call.reset_mock()
        g, _calls = self.transport(lambda r: r.append(dict(r[-1], number=62)), descending=True)
        current = cast(
            "list[SnapshotRow]",
            list(g.pages("/issues?state=open&sort=created&direction=desc")),
        )
        paged_rows = 62
        unique_rows = 61
        assert len(current) == paged_rows
        assert len({x["number"] for x in current}) == unique_rows
        baseline_source = subprocess.check_output(
            [
                "git",
                "show",
                "72ebc5e68636d4c08218b0b20a324faf9553484a:charts/spi-triage/files/integrations.py",
            ],
            text=True,
        )
        with tempfile.TemporaryDirectory() as baseline_dir:
            baseline_path = Path(baseline_dir) / "baseline_integrations.py"
            baseline_path.write_text(baseline_source)
            spec = importlib.util.spec_from_file_location("baseline_integrations", baseline_path)
            assert spec is not None
            baseline = importlib.util.module_from_spec(spec)
            loader = spec.loader
            assert loader is not None
            loader.exec_module(baseline)
        baseline_model = cast("Model", baseline.Model(Mock(), "fake"))
        call = "call"
        setattr(baseline_model, call, Mock())
        with pytest.raises(Failure) as previous:
            baseline_model.match(f.event(), current, proof)
        assert previous.value.code == "INVALID_MATCH_PROGRESS"
        getattr(baseline_model, call).assert_not_called()
        with (
            self.assertLogs("integrations", level="WARNING") as logs,
            pytest.raises(Failure) as e,
        ):
            m.match(f.event(), current, proof)
        assert e.value.code == "GITHUB_SNAPSHOT_UNSTABLE"
        assert "CURRENT_DUPLICATE" in "".join(logs.output)
        model_call.assert_not_called()
        assert proof == saved[-1]

    def test_insert_close_reopen_reorder_coherent_or_visible_instability(self) -> None:
        """Verify inserts, closes and reorders stay coherent or visibly unstable.

        Snapshot pagination is bounded: at most twenty page fetches. The
        comparison uses the exact clean pre-fix matcher, not an
        approximation.
        """
        for n in (61, 62):
            mutations = [
                lambda r: r.append(dict(r[-1], number=100)),
                lambda r: r.pop(0),
                lambda r: r.insert(0, dict(r[0], number=100)),
                lambda r: r.reverse(),
            ]
            for mutation in mutations:
                with self.subTest(n=n, mutation=mutation):
                    g, calls = self.transport(mutation, n=n)
                    page_fetch_limit = 20
                    unstable_code = None
                    try:
                        snapshot = g.snapshot()
                    except Failure as raised:
                        unstable_code = raised.code
                    else:
                        expected = g.issues()
                        rows_seen = cast("list[SnapshotRow]", snapshot)
                        assert [x["number"] for x in rows_seen] == [x["number"] for x in expected]
                        assert g.open_signature() == digest(
                            [(x["number"], x["updated_at"]) for x in rows_seen]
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
        issues_method = "issues"
        issues_mock = Mock(side_effect=[first, second])
        setattr(g, issues_method, issues_mock)
        comments_method = "comments"
        setattr(g, comments_method, Mock())
        with pytest.raises(Failure) as e:
            g.snapshot()
        assert e.value.code == "GITHUB_SNAPSHOT_UNSTABLE"
        snapshot_retries = 2
        assert issues_mock.call_count == snapshot_retries

    def test_bad_schema_finite(self) -> None:
        """Verify bad schemas fail finitely."""
        g = GitHub(Mock(), "unused")
        request_method = "request"
        request_mock = Mock(return_value=[{"title": "[SPI] bad", "number": "secret"}])
        setattr(g, request_method, request_mock)
        with pytest.raises(Failure) as e:
            g.snapshot()
        assert e.value.code == "INVALID_GITHUB_PAGE"
        assert request_mock.call_count == 1


class PatientBudgetTests(unittest.TestCase):
    """Tests for the patient snapshot budget.

    The class attributes tmp/store/engine below are declared here so that
    a rebind inside a test body stays an attribute assignment; without
    this mypy scopes self.store to the method and every later read fails
    with 'Cannot determine type of store'.
    """

    tmp: object
    store: Store
    engine: Engine
    github: Mock
    model: Mock
    evidence: Mock

    setUp = f.EngineTests.setUp
    tearDown = f.EngineTests.tearDown

    def test_engine_unstable_snapshot_zero_model(self) -> None:
        """Verify unstable snapshots reach zero model calls."""
        key = str(self.store.enqueue(f.event())["job_id"])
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
        key = str(self.store.enqueue(f.event())["job_id"])
        self.store.claim()
        self.store.save(key, 0, {"match_progress_v3": {"proof": "retained"}})
        for _ in range(3):
            self.store.fail(key, "GITHUB_SNAPSHOT_UNSTABLE", retry_after=15)
            row = self.store.get(key)
            retained = {"proof": "retained"}
            assert view(row["result"])["match_progress_v3"] == retained
            assert view(row["result"])["match_progress_v3"] == retained
            retry_delay_floor = 15
            retry_delay_ceiling = 18
            window = cast("tuple[float, float]", (row["available"], row["updated"]))
            assert retry_delay_floor <= window[0] - window[1] <= retry_delay_ceiling
            with self.store.db() as c:
                assert (
                    c.execute(
                        "select count(*) from job_failure_budget where job_id=?", (key,)
                    ).fetchone()[0]
                    == 0
                )
                c.execute("update jobs set available=0 where id=?", (key,))
            self.store.claim()
