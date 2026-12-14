"""Synthetic problem-level links must preserve independent incident admission."""

from dataclasses import replace

import pytest

from services.spi.backend.episode_policy import Observation, simulate
from services.spi.scripts.cronjob_recurrence import REVIEW_SECONDS, RunEvidence, candidates

A = Observation(
    "a",
    "one",
    100,
    "firing",
    "medium",
    "cluster",
    "ns",
    "job",
    "owner",
    "uid-a",
    "exit",
    "evidence",
    "impact",
)
B = replace(A, marker="b", episode="two", observed=200, job_uid="uid-b")
PROOF = RunEvidence("cluster", "ns", "uid-a", "CronJob", "owner", "owner", "image", "exception")


def _facts(*events: Observation) -> dict[str, RunEvidence]:
    return {
        event.marker: replace(
            PROOF,
            job_uid=event.job_uid,
            cluster=event.cluster,
            namespace=event.namespace,
            controller_uid=event.owner_uid,
            cronjob_uid=event.owner_uid,
        )
        for event in events
    }


def test_runs_stay_independent_across_late_resolution() -> None:
    repeat = replace(A, marker="same", episode="repeat", observed=110)
    end = replace(A, marker="end", status="resolved", observed=300)
    events = [A, repeat, B, end, A]
    decisions = simulate(events)
    assert [row.action for row in decisions] == [
        "analyze",
        "timeline",
        "analyze",
        "recovery",
        "duplicate",
    ]
    (group,) = candidates(events, _facts(A, B, repeat))
    first, second = group.runs
    assert first.markers == (("a", "end"), ("same", None))
    assert second.markers == (("b", None),)
    assert (first.first_seen, first.last_seen) == (A.observed, repeat.observed)
    assert simulate(events) == decisions


def test_same_uid_alone_cannot_recur() -> None:
    other = replace(B, job_uid=A.job_uid)
    assert not candidates([A, other, A], _facts(A, other))


@pytest.mark.parametrize(
    "changed",
    [
        replace(B, owner_uid="recreated"),
        replace(B, namespace="other"),
        replace(B, cluster="other"),
        replace(B, family="specialized"),
        replace(B, impact_digest="new"),
        replace(B, evidence_digest="new"),
        replace(B, severity="low"),
        replace(B, severity="high"),
        replace(B, severity="critical"),
        replace(B, severity="unknown"),
        replace(B, failure_mode="oom"),
        replace(B, owner_uid=" "),
    ],
)
def test_different_or_incomplete_facts(changed: Observation) -> None:
    assert not candidates([A, changed], _facts(A, changed))


@pytest.mark.parametrize(
    "proof",
    [
        replace(PROOF, cronjob_uid="replacement"),
        replace(PROOF, controller_kind="Job"),
        replace(PROOF, job_uid="wrong"),
        replace(PROOF, cluster="other"),
        replace(PROOF, namespace="other"),
        replace(PROOF, controller_uid="wrong"),
        replace(PROOF, image_digest="other"),
        replace(PROOF, failure_signature="different"),
        replace(PROOF, failure_signature=" "),
    ],
)
def test_require_matching_snapshot(proof: RunEvidence) -> None:
    facts = _facts(B)
    assert not candidates([A, B], facts)
    facts[A.marker] = proof
    assert not candidates([A, B], facts)


def test_exclude_mixed_run_even_if_first_firing_matches() -> None:
    escalation = replace(A, marker="critical", episode="three", severity="critical", observed=300)
    assert not candidates([A, B, escalation], _facts(A, B, escalation))


def test_recovery_scope_mismatch_never_attaches() -> None:
    wrong = replace(A, marker="r", status="resolved", job_uid=B.job_uid)
    (group,) = candidates([A, B, wrong], _facts(A, B))
    assert group.runs[0].markers == (("a", None),)


def test_first_seen_window_is_bounded_even_for_reordered_inputs() -> None:
    boundary = replace(
        B, marker="c", episode="three", job_uid="c", observed=A.observed + REVIEW_SECONDS
    )
    last = replace(
        boundary, marker="d", episode="four", job_uid="d", observed=boundary.observed + 1
    )
    events = [last, B, A, boundary]
    groups = candidates(events, _facts(*events))
    assert [[r.job_uid for r in c.runs] for c in groups] == [["uid-a", "uid-b"], ["c", "d"]]


def test_synthetic_repeated_schedule_preserves_every_analysis() -> None:
    count = 220
    runs = [
        replace(
            A, marker=f"f{i}", episode=f"e{i}", job_uid=f"job{i}", observed=A.observed + i * 300
        )
        for i in range(count)
    ]
    events: list[Observation] = []
    for event in runs:
        events.extend(
            (
                event,
                replace(
                    event,
                    marker="r" + event.marker,
                    observed=event.observed + 60,
                    status="resolved",
                ),
            )
        )
    assert candidates(events, {}) == []
    (group,) = candidates(events, _facts(*runs))
    assert len(group.runs) == count
    assert [run.markers for run in group.runs] == [
        ((event.marker, "r" + event.marker),) for event in runs
    ]
    assert [row.action for row in simulate(events)] == ["analyze", "recovery"] * count
