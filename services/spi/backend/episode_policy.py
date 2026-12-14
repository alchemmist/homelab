"""Offline Job admission experiment; not a production queue or publication decision."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

MAX_EPISODE_SECONDS = 1800
Action = Literal["analyze", "timeline", "duplicate", "recovery", "unmatched_recovery"]


@dataclass(frozen=True)
class Observation:
    """Represent pre-inference facts, not model severity or a generated summary."""

    marker: str
    episode: str
    observed: int
    status: Literal["firing", "resolved"]
    severity: str
    cluster: str
    namespace: str
    family: str
    owner_uid: str
    job_uid: str
    failure_mode: str
    evidence_digest: str
    impact_digest: str

    def scope(self) -> tuple[str, ...]:
        """Never infer owners from a pod suffix, a job name, or a time window."""
        return (
            self.cluster,
            self.namespace,
            self.family,
            self.owner_uid,
            self.job_uid,
            self.failure_mode,
        )

    def eligible(self) -> bool:
        """Require strong facts; high, critical and unknown signals remain independent."""
        return self.severity in {"low", "medium"} and all(
            field.strip() for field in (*self.scope(), self.evidence_digest, self.impact_digest)
        )


@dataclass(frozen=True)
class Decision:
    """Retain the original marker even when a symptom is linked to an earlier analysis."""

    marker: str
    action: Action
    anchor: str


def simulate(observations: list[Observation]) -> list[Decision]:
    """Replay receipt order with an absolute window and exact episode recovery barriers."""
    active: dict[tuple[str, ...], Observation] = {}
    members: dict[str, Decision] = {}
    closed: set[str] = set()
    seen: dict[str, Observation] = {}
    anchors: dict[str, str] = {}
    ledger: list[Decision] = []
    for event in observations:
        if not event.marker or not event.episode or event.status not in {"firing", "resolved"}:
            raise ValueError
        if event.marker in seen:
            if seen[event.marker] != event:
                msg = "CONFLICTING_MARKER"
                raise ValueError(msg)
            ledger.append(Decision(event.marker, "duplicate", anchors[event.marker]))
            continue
        seen[event.marker] = event
        if event.status == "resolved":
            closed.add(event.episode)
            member = members.pop(event.episode, None)
            if member is None:
                ledger.append(Decision(event.marker, "unmatched_recovery", event.marker))
            else:
                ledger.append(Decision(event.marker, "recovery", member.anchor))
                original = seen[member.anchor]
                if active.get(original.scope()) == original:
                    del active[original.scope()]
            anchors[event.marker] = ledger[-1].anchor
            continue
        if event.episode in members:
            raise ValueError
        decision = _fire(event, active, closed)
        if event.episode not in closed:
            members[event.episode] = decision
        ledger.append(decision)
        anchors[event.marker] = decision.anchor
    return ledger


def _fire(
    event: Observation, active: dict[tuple[str, ...], Observation], closed: set[str]
) -> Decision:
    """Keep late arrivals visible without reopening a recovered episode."""
    scope = event.scope()
    prior = active.get(scope)
    if event.episode in closed:
        return Decision(event.marker, "analyze", event.marker)
    if not event.eligible():
        active.pop(scope, None)
    elif prior and _unchanged(prior, event):
        return Decision(event.marker, "timeline", prior.marker)
    elif prior and event.observed < prior.observed:
        active.pop(scope, None)
    else:
        active[scope] = event
    return Decision(event.marker, "analyze", event.marker)


def _unchanged(prior: Observation, event: Observation) -> bool:
    """Bound the window from first analysis, not from the most recent repeated symptom."""
    return (
        0 <= event.observed - prior.observed < MAX_EPISODE_SECONDS
        and event.severity == prior.severity
        and event.evidence_digest == prior.evidence_digest
        and event.impact_digest == prior.impact_digest
    )
