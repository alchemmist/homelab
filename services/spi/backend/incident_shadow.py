"""Pure incident policy and offline replay. Does not perform I/O beyond policy loading."""

import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TypedDict, Unpack

POLICY = json.loads(Path(__file__).with_name("incident_policy.json").read_text())
FAMILY = {name: family for family, names in POLICY["families"].items() for name in names}
if len(FAMILY) != sum(map(len, POLICY["families"].values())):
    msg = "Ambiguous incident family"
    raise ValueError(msg)


@dataclass(frozen=True)
class Evidence:
    """Only supply independently verified facts, never inferred from alert annotations."""

    service: str = ""
    integrity_risk: bool = False
    urgent_action: bool = False
    independent_failures: int = 0
    no_capacity: bool = False
    confirmed_seconds: int = 0
    blind_seconds: int = 0


@dataclass(frozen=True)
class Decision:
    """Versioned policy outcome."""

    priority: str
    reason: str
    version: str = POLICY["version"]


EMPTY_EVIDENCE = Evidence()
BLIND_LIMIT = 300
IMPACT_WINDOW = 120
FAILURE_THRESHOLD = 2
RECOVERY_GAP = 60
RECOVERY_WINDOW = 300
STORM_RESET = 600
BURST_LIMIT = 3


def classify(name: str, severity: str, facts: Evidence = EMPTY_EVIDENCE) -> Decision:
    """Prioritize verified risks before label-based classification."""
    if facts.integrity_risk:
        return Decision("P0", "verified-data-risk")
    if facts.urgent_action:
        return Decision("P1", "immediate-action")
    if severity.lower() in {"critical", "high"}:
        return Decision("P1", "protected-severity")
    if facts.service in POLICY["core"] + POLICY["approved_applications"]:
        if facts.blind_seconds > BLIND_LIMIT:
            return Decision("P1", "critical-visibility-lost")
        if facts.confirmed_seconds >= IMPACT_WINDOW and (
            facts.independent_failures >= FAILURE_THRESHOLD
            or (facts.independent_failures == 1 and facts.no_capacity)
        ):
            return Decision("P1", "confirmed-critical-impact")
    return _by_family(name, severity)


def _by_family(name: str, severity: str) -> Decision:
    """Map known noncritical alert families."""
    family = FAMILY.get(name)
    if not family or severity not in {"warning", "info", "none"}:
        return Decision("review", "unclassified")
    if family == "diagnostic":
        return Decision("Info", family)
    if family == "maintenance":
        return Decision("P3", family)
    return Decision("P2", family)


@dataclass(frozen=True)
class Placement:
    """Historical UID binding covering the onset of a pod symptom, in epoch seconds."""

    cluster: str
    pod_uid: str
    node_uid: str
    valid_from: int
    valid_until: int


class PodSymptom(TypedDict):
    """Identity and timing of a potential node-related symptom."""

    cluster: str
    node_uid: str
    pod_uid: str
    node_start: int
    pod_start: int
    node_end: int
    priority: str


def related_pod(binding: Placement, **symptom: Unpack[PodSymptom]) -> bool:
    """Require matching historical identities and overlapping onset."""
    cluster = symptom["cluster"]
    node_uid = symptom["node_uid"]
    pod_uid = symptom["pod_uid"]
    node_start = symptom["node_start"]
    pod_start = symptom["pod_start"]
    node_end = symptom["node_end"]
    priority = symptom["priority"]
    return bool(
        cluster
        and node_uid
        and pod_uid
        and priority == "P2"
        and (cluster, node_uid, pod_uid) == (binding.cluster, binding.node_uid, binding.pod_uid)
        and binding.valid_from <= pod_start < binding.valid_until
        and node_start <= node_end
        and node_start - 120 <= pod_start <= node_end
    )


@dataclass(frozen=True)
class Observation:
    """One complete incident assessment, not an individual member's resolved notification."""

    episode: str
    at: int
    state: Literal["firing", "healthy", "unknown"]
    decision: Decision


@dataclass
class Incident:
    """Mutable replay state for one episode."""

    priority: str
    last: int
    recovering_since: int | None = None
    closed: bool = False
    paged: bool = False
    escalated: bool = False


def _validate_episode(event: Observation) -> None:
    """Reject observations without a stable identity."""
    if not event.episode:
        msg = "Missing episode ID"
        raise ValueError(msg)


def replay(events: list[Observation]) -> list[str]:
    """Simulate receipt order for immutable episode IDs with positive recovery observations."""
    active: dict[str, Incident] = {}
    actions = []
    for event in events:
        _validate_episode(event)
        item = active.get(event.episode)
        priority = event.decision.priority
        if item and (item.closed or event.at <= item.last):
            actions.append("ignored")
            continue
        if item is None:
            if event.state != "firing":
                actions.append("unmatched")
                continue
            item = active[event.episode] = Incident(priority, event.at)
        previous = item.last
        item.last = event.at
        if event.state == "unknown":
            item.recovering_since = None
            actions.append("unknown")
        elif event.state == "healthy":
            if item.recovering_since is None or event.at - previous > RECOVERY_GAP:
                item.recovering_since = event.at
            item.closed = event.at - item.recovering_since >= RECOVERY_WINDOW
            actions.append("resolve" if item.closed else "recovering")
        else:
            item.recovering_since = None
            item.priority = priority
            if not item.paged and priority in {"P0", "P1"}:
                item.paged = True
                item.escalated = priority == "P0"
                actions.append("open")
            elif item.paged and priority == "P0" and not item.escalated:
                item.escalated = True
                actions.append("escalate")
            else:
                actions.append("timeline")
    return actions


def summarize(alerts: list[dict[str, dict[str, str]]]) -> dict[str, object]:
    """Produce label-only triage counts, not a notification forecast."""
    counts: Counter[str] = Counter()
    review: Counter[str] = Counter()
    for alert in alerts:
        if alert["status"]["state"] != "active":
            continue
        labels = alert["labels"]
        name = labels["alertname"]
        decision = classify(name, labels.get("severity", ""))
        counts[decision.priority] += 1
        if name not in FAMILY or decision.priority == "review":
            review[name] += 1
    return {
        "version": POLICY["version"],
        "label_only": dict(counts),
        "needs_review": dict(review),
    }


@dataclass(frozen=True)
class Intent:
    """One unique ordered intent for a single authorized recipient in a replay."""

    episode: str
    at: int
    priority: str
    action: Literal["open", "escalate", "update", "resolve"]


def recipient_replay(
    intents: list[Intent], subscribed_at: int, unsubscribed_at: int | None = None
) -> list[str]:
    """Project a subscription interval without sending or storing recipient data."""
    recent: list[int] = []
    opened: set[str] = set()
    escalated: set[str] = set()
    burst: set[str] = set()
    last_p1 = None
    storm = False
    effects = []
    previous = None
    for intent in intents:
        now, key = intent.at, intent.episode
        if previous is not None and now < previous:
            msg = "Replay must be ordered"
            raise ValueError(msg)
        previous = now
        if now <= subscribed_at or (unsubscribed_at is not None and now >= unsubscribed_at):
            effects.append("skip")
        elif intent.action in {"update", "resolve"}:
            effects.append("edit-burst" if key in burst else "edit" if key in opened else "skip")
        elif intent.priority == "P0" and key not in escalated:
            opened.add(key)
            escalated.add(key)
            burst.discard(key)
            effects.append("push-P0")
        elif key in opened or intent.priority != "P1":
            effects.append("skip")
        else:
            opened.add(key)
            if last_p1 is not None and now - last_p1 >= STORM_RESET:
                storm = False
            last_p1 = now
            recent = [timestamp for timestamp in recent if timestamp > now - 300]
            if storm or len(recent) >= BURST_LIMIT:
                burst.add(key)
                effects.append("edit-burst" if storm else "push-burst")
                storm = True
            else:
                effects.append("push-P1")
            recent.append(now)
    return effects
