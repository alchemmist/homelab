"""Join private SPI job projections to independently verified publication receipts offline."""

import json
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

KEY = re.compile("[0-9a-f]{64}")
PUBLISH = 3
FINISHED = 4
STATES = ("queued", "retry", "processing", "dead", "complete", "cancelled")


@dataclass(frozen=True)
class Job:
    """Project only job identity and persisted write state, never event or result bodies."""

    key: str
    state: str
    stage: int
    issue: int = 0
    intent_number: int | None = None
    primary_done: bool = False


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError
    return fields


def _intent(intent: str) -> tuple[int, bool]:
    if not isinstance(intent, str):
        raise TypeError
    fields = json.loads(intent, object_pairs_hook=_unique_fields)
    if not isinstance(fields, dict) or fields.keys() - {"number", "primary_done"}:
        raise ValueError
    number = fields.get("number")
    done = fields.get("primary_done", False)
    if type(number) is not int or number <= 0 or type(done) is not bool:
        raise ValueError
    return number, done


def project_job(key: str, state: str, stage: int, issue: int, intent: str | None) -> Job:
    """Decode the original intent text before any duplicate-key normalization."""
    if intent is None:
        return Job(key, state, stage, issue)
    try:
        number, done = _intent(intent)
    except (TypeError, ValueError, RecursionError):
        message = "INVALID_INTENT_PROJECTION"
        raise ValueError(message) from None
    return Job(key, state, stage, issue, number, done)


@dataclass(frozen=True)
class Receipt:
    """One trusted primary marker on a distinct GitHub object in the configured repository."""

    key: str
    issue: int
    kind: str
    object_id: int


@dataclass(frozen=True)
class Finding:
    """Preserve every original destination, including closed issues, without choosing a retry."""

    key: str
    state: str | None
    original: int | None
    receipts: tuple[Receipt, ...]
    outcome: str


def _valid(job: Job) -> bool:
    if job.state not in STATES or type(job.stage) is not int or not 0 <= job.stage <= FINISHED:
        return False
    if type(job.issue) is not int or type(job.primary_done) is not bool:
        return False
    if job.state == "cancelled":
        return (
            job.stage < FINISHED
            and job.issue == 0
            and job.intent_number is None
            and not job.primary_done
        )
    if job.state == "complete" or job.stage == FINISHED:
        return (
            job.stage == FINISHED
            and job.state == "complete"
            and job.issue >= 0
            and job.intent_number is None
            and not job.primary_done
        )
    if job.issue != 0 or job.intent_number is None:
        return job.issue == 0 and not job.primary_done
    return job.stage == PUBLISH and type(job.intent_number) is int and job.intent_number > 0


def _classify(job: Job | None, receipts: tuple[Receipt, ...]) -> str:
    if len(receipts) > 1:
        return "multiple_primaries"
    if job is None:
        return "outside_job_snapshot"
    if not _valid(job):
        return "inconsistent_job"
    return _match(job, receipts)


def _match(job: Job, receipts: tuple[Receipt, ...]) -> str:
    target = job.issue or job.intent_number
    if not target:
        if receipts:
            return "unexpected_primary"
        holds = {"cancelled": "verify_cancellation", "complete": "verify_no_publication"}
        return holds.get(job.state, "no_persisted_intent")
    if not receipts:
        return "missing_confirmation" if job.primary_done or job.issue else "ambiguous_write"
    if receipts[0].issue != target:
        return "target_conflict"
    if job.issue:
        return "complete_confirmed"
    return "primary_pending_artifacts" if job.primary_done else "primary_found_for_intent"


def audit(jobs: Iterable[Job], receipts: Iterable[Receipt]) -> list[Finding]:
    """Account for the union of keys. Reject ambiguous projections, including page overlap."""
    ledger: dict[str, Job] = {}
    for job in jobs:
        if not KEY.fullmatch(job.key) or job.key in ledger:
            message = "INVALID_JOB_SNAPSHOT"
            raise ValueError(message)
        ledger[job.key] = job
    objects = set()
    by_key: dict[str, list[Receipt]] = defaultdict(list)
    for receipt in receipts:
        identity = (receipt.kind, receipt.object_id)
        if (
            receipt.kind not in ("issue", "comment")
            or not KEY.fullmatch(receipt.key)
            or type(receipt.issue) is not int
            or receipt.issue <= 0
            or type(receipt.object_id) is not int
            or receipt.object_id <= 0
            or identity in objects
        ):
            message = "INVALID_RECEIPT_SNAPSHOT"
            raise ValueError(message)
        objects.add(identity)
        by_key[receipt.key].append(receipt)
    findings = []
    for key in sorted(ledger.keys() | by_key.keys()):
        row = ledger.get(key)
        hits = tuple(sorted(by_key[key], key=lambda r: (r.issue, r.kind, r.object_id)))
        findings.append(
            Finding(
                key,
                row.state if row else None,
                (row.issue or row.intent_number) if row else None,
                hits,
                _classify(row, hits),
            )
        )
    return findings
