"""Rehearse SPI publication reconciliation with no store, provider or GitHub connection."""

from dataclasses import replace

import pytest

from services.spi.scripts.publication_audit import Job, Receipt, audit, project_job

KEY = "a" * 64
OLD = Receipt(KEY, 17, "comment", 12)
NEW = Receipt(KEY, 9001, "comment", 13)
WAIT = Job(KEY, "dead", 3, intent_number=17)
SAVED = replace(WAIT, primary_done=True)
DONE = Job(KEY, "complete", 4, 17)
NO_INTENT = Job(KEY, "retry", 3)


@pytest.mark.parametrize(
    ("job", "hits", "outcome"),
    [
        (WAIT, [], "ambiguous_write"),
        (WAIT, [OLD], "primary_found_for_intent"),
        (WAIT, [NEW], "target_conflict"),
        (WAIT, [NEW, OLD], "multiple_primaries"),
        (SAVED, [], "missing_confirmation"),
        (SAVED, [OLD], "primary_pending_artifacts"),
        (DONE, [OLD], "complete_confirmed"),
        (DONE, [], "missing_confirmation"),
        (DONE, [NEW], "target_conflict"),
        (NO_INTENT, [], "no_persisted_intent"),
        (NO_INTENT, [OLD], "unexpected_primary"),
        (replace(WAIT, intent_number=0), [OLD], "inconsistent_job"),
        (replace(WAIT, stage=2), [], "inconsistent_job"),
        (replace(DONE, state="retry"), [OLD], "inconsistent_job"),
        (replace(NO_INTENT, primary_done=True), [], "inconsistent_job"),
    ],
)
def test_original_target_only(job: Job, hits: list[Receipt], outcome: str) -> None:
    (finding,) = audit([job], hits)
    assert finding.outcome == outcome
    assert finding.state == job.state
    assert set(finding.receipts) == set(hits)


def test_cutover_and_rollback_preserve_every_key() -> None:
    successor = replace(NEW, key="b" * 64)
    outside = replace(OLD, key="c" * 64, object_id=100)
    jobs = [
        WAIT,
        replace(DONE, key=successor.key, issue=successor.issue),
        replace(NO_INTENT, key="d" * 64),
    ]
    receipts = [OLD, outside, successor]
    rows = audit(jobs, receipts)
    assert rows == audit(reversed(jobs), reversed(receipts))
    assert [row.outcome for row in rows] == [
        "primary_found_for_intent",
        "complete_confirmed",
        "outside_job_snapshot",
        "no_persisted_intent",
    ]
    assert [row.original for row in rows] == [17, 9001, None, None]


@pytest.mark.parametrize(
    ("jobs", "receipts"),
    [
        ([WAIT, WAIT], []),
        ([WAIT, DONE], []),
        ([], [OLD, OLD]),
        ([], [OLD, replace(OLD, key="b" * 64)]),
        ([], [replace(OLD, issue=0)]),
        ([replace(WAIT, key="")], []),
    ],
)
def test_inconsistent_projection_stops(jobs: list[Job], receipts: list[Receipt]) -> None:
    with pytest.raises(ValueError):
        audit(jobs, receipts)


@pytest.mark.parametrize(
    "intent",
    [
        "",
        "null",
        "[]",
        "{}",
        "not-json",
        '{"number":false}',
        '{"number":0}',
        '{"number":17.0}',
        '{"number":"17"}',
        '{"number":17,"number":50}',
        '{"number":17,"primary_done":1}',
        '{"number":17,"private":"hidden"}',
        '{"number":17,"primary_done":true,"primary_done":false}',
    ],
)
def test_ambiguous_intent_projection(intent: str) -> None:
    with pytest.raises(ValueError, match=r"^INVALID_INTENT_PROJECTION$"):
        project_job(KEY, "dead", 3, 0, intent)


def test_original_intent_projection() -> None:
    assert project_job(KEY, "retry", 3, 0, None) == NO_INTENT
    assert project_job(KEY, "dead", 3, 0, '{"number":17}') == WAIT
    assert project_job(KEY, "dead", 3, 0, '{"primary_done":true,"number":17}') == SAVED


@pytest.mark.parametrize(
    ("job", "hold"),
    [
        (Job(KEY, "cancelled", 2), "verify_cancellation"),
        (Job(KEY, "complete", 4), "verify_no_publication"),
    ],
)
def test_terminal_rows_without_destination_still_require_evidence(job: Job, hold: str) -> None:
    assert audit([job], [])[0].outcome == hold
    assert audit([job], [OLD])[0].outcome == "unexpected_primary"
    assert audit([replace(job, intent_number=17)], [])[0].outcome == "inconsistent_job"
