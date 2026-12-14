"""Exercise human disagreement with the shadow policy, not production suppression."""

from dataclasses import replace

import pytest

from services.spi.backend.episode_policy import Observation
from services.spi.scripts.episode_review import Review, score

FIRST = Observation(
    "private-a", "a", 100, "firing", "medium", "c", "n", "job", "o", "j", "exit", "e", "i"
)
NEXT = replace(FIRST, marker="private-b", episode="b", observed=110)
END = replace(FIRST, marker="private-end", status="resolved", observed=120)
A = Review(FIRST.marker, "private-incident", "ordinary", True)
B = Review(NEXT.marker, "private-other", "critical", True)


def test_underrated_distinct_critical_firing_and_exact_redelivery() -> None:
    result = score([FIRST, NEXT, NEXT, END], [B, A])
    assert result["critical_fn"] == result["false_merges"] == 1
    assert result["ordinary_tp"] == result["duplicate"] == result["recovery"] == 1
    assert result["unique_firings"] == result["reviewed_incidents"] == 2
    assert "private" not in str(result)


def test_same_incident_escalation_is_not_a_cross_incident_merge() -> None:
    escalation = replace(B, incident=A.incident, priority="high")
    result = score([FIRST, NEXT], [A, escalation])
    assert result["high_fn"] == 1
    assert result["false_merges"] == 0
    redundant = replace(escalation, needs_analysis=False)
    assert score([FIRST, NEXT], [A, redundant])["high_tn"] == 1
    assert score([FIRST, END, NEXT], [A, redundant])["high_fp"] == 1


@pytest.mark.parametrize(
    "labels",
    [
        [],
        [A],
        [A, B, B],
        [A, B, replace(B, marker=END.marker)],
        [A, replace(B, incident=" ")],
        [replace(A, needs_analysis=False), B],
    ],
)
def test_incomplete_or_inconsistent_labels_fail_closed(labels: list[Review]) -> None:
    with pytest.raises(ValueError):
        score([FIRST, NEXT, END], labels)


def test_empty_experiment_is_not_a_clean_review() -> None:
    with pytest.raises(ValueError, match="REVIEW_COVERAGE_MISMATCH"):
        score([], [])
