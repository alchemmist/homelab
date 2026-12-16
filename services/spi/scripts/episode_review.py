"""Score offline SPI admission against independently reviewed firing markers."""

from collections import Counter
from dataclasses import dataclass
from typing import Literal

from services.spi.backend.episode_policy import Observation, simulate


@dataclass(frozen=True)
class Review:
    """Use a private incident pseudonym and human priority, not the policy prediction."""

    marker: str
    incident: str
    priority: Literal["ordinary", "high", "critical"]
    needs_analysis: bool


def _identifier(value: object) -> bool:
    return isinstance(value, str) and bool(value) and value == value.strip()


def _index(labels: list[Review]) -> dict[str, Review]:
    indexed: dict[str, Review] = {}
    for label in labels:
        if (
            not _identifier(label.marker)
            or label.marker in indexed
            or not _identifier(label.incident)
            or label.priority not in ("ordinary", "high", "critical")
            or type(label.needs_analysis) is not bool
        ):
            msg = "INVALID_REVIEW"
            raise ValueError(msg)
        indexed[label.marker] = label
    return indexed


def score(events: list[Observation], labels: list[Review]) -> dict[str, int]:
    """Compare one decision per unique firing, preserving receipt order and recovery barriers."""
    reviewed = _index(labels)
    firings = {event.marker for event in events if event.status == "firing"}
    if not firings or reviewed.keys() != firings:
        msg = "REVIEW_COVERAGE_MISMATCH"
        raise ValueError(msg)
    counts = Counter({"receipts": len(events), "unique_firings": len(firings), "false_merges": 0})
    for action in ("analyze", "timeline", "duplicate", "recovery", "unmatched_recovery"):
        counts[action] = 0
    for priority in ("ordinary", "high", "critical"):
        for cell in ("tp", "fp", "tn", "fn"):
            counts[f"{priority}_{cell}"] = 0
    incidents: set[str] = set()
    for decision in simulate(events):
        counts[decision.action] += 1
        if decision.action not in ("analyze", "timeline"):
            continue
        label = reviewed[decision.marker]
        if label.incident not in incidents and not label.needs_analysis:
            msg = "FIRST_FIRING_REQUIRES_ANALYSIS"
            raise ValueError(msg)
        incidents.add(label.incident)
        analyze = decision.action == "analyze"
        correct = analyze == label.needs_analysis
        cell = ("t" if correct else "f") + ("p" if analyze else "n")
        counts[f"{label.priority}_{cell}"] += 1
        if reviewed[decision.anchor].incident != label.incident:
            counts["false_merges"] += 1
    counts["reviewed_incidents"] = len(incidents)
    return dict(counts)
