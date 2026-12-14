"""Link verified CronJob runs for offline review without changing SPI admission decisions."""

from collections import defaultdict
from dataclasses import dataclass

from services.spi.backend.episode_policy import Observation, simulate

REVIEW_SECONDS = 24 * 60 * 60


@dataclass(frozen=True)
class RunEvidence:
    """Record verified Job and CronJob identities from the same private evidence snapshot."""

    cluster: str
    namespace: str
    job_uid: str
    controller_kind: str
    controller_uid: str
    cronjob_uid: str
    image_digest: str
    failure_signature: str

    def matches(self, event: Observation) -> bool:
        """Reject absent ancestry, owner replacement and evidence from another scope."""
        return (
            event.eligible()
            and self.cluster == event.cluster
            and self.namespace == event.namespace
            and self.job_uid == event.job_uid
            and self.controller_kind == "CronJob"
            and self.controller_uid == self.cronjob_uid == event.owner_uid
            and self.job_uid != self.cronjob_uid
            and bool(self.image_digest.strip())
            and bool(self.failure_signature.strip())
        )


@dataclass(frozen=True)
class Run:
    """Preserve every firing and its exact episode recovery marker, if observed."""

    job_uid: str
    first_seen: int
    last_seen: int
    markers: tuple[tuple[str, str | None], ...]


@dataclass(frozen=True)
class Candidate:
    """Suggest a review group, not a common cause, closure or suppression decision."""

    cluster: str
    namespace: str
    cronjob_uid: str
    family: str
    runs: tuple[Run, ...]


def _eligible_runs(
    events: list[Observation], evidence: dict[str, RunEvidence]
) -> list[tuple[Observation, RunEvidence, Run]]:
    """Reject the entire run if any firing lacks evidence or changes diagnostic context."""
    grouped: dict[tuple[str, str, str], list[Observation]] = defaultdict(list)
    recoveries: dict[tuple[str, ...], str] = {}
    for event, decision in zip(events, simulate(events), strict=True):
        if decision.action == "recovery":
            recoveries[event.episode, *event.scope()] = event.marker
        if event.status == "firing" and decision.action != "duplicate":
            grouped[event.cluster, event.namespace, event.job_uid].append(event)
    result = []
    for firings in grouped.values():
        first = firings[0]
        facts = evidence.get(first.marker)
        if not facts or not facts.matches(first):
            continue
        if any(
            evidence.get(event.marker) != facts
            or event.scope() != first.scope()
            or event.severity != first.severity
            or event.impact_digest != first.impact_digest
            or event.evidence_digest != first.evidence_digest
            for event in firings
        ):
            continue
        seen = [event.observed for event in firings]
        markers = tuple(
            (event.marker, recoveries.get((event.episode, *event.scope()))) for event in firings
        )
        result.append((first, facts, Run(first.job_uid, min(seen), max(seen), markers)))
    return result


def candidates(events: list[Observation], evidence: dict[str, RunEvidence]) -> list[Candidate]:
    """Partition distinct runs by exact facts and a non-sliding first-seen review window."""
    groups: dict[tuple[str, ...], list[Run]] = defaultdict(list)
    for event, facts, run in _eligible_runs(events, evidence):
        key: tuple[str, ...] = (
            event.cluster,
            event.namespace,
            event.owner_uid,
            event.family,
            event.failure_mode,
            event.severity,
            event.impact_digest,
            event.evidence_digest,
            facts.image_digest,
            facts.failure_signature,
        )
        groups[key].append(run)
    result = []
    for key, runs in sorted(groups.items()):
        cluster, namespace, owner, family = key[:4]
        window: list[Run] = []
        for run in sorted(runs, key=lambda item: (item.first_seen, item.job_uid)):
            if window and run.first_seen - window[0].first_seen >= REVIEW_SECONDS:
                if len(window) > 1:
                    result.append(Candidate(cluster, namespace, owner, family, tuple(window)))
                window = []
            window.append(run)
        if len(window) > 1:
            result.append(Candidate(cluster, namespace, owner, family, tuple(window)))
    return result
