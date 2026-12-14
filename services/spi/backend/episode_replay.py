"""Offline SPI review replay. No production imports, credentials, writes or inference."""

from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime
from itertools import pairwise
from urllib.parse import parse_qs

GENERIC = "KubeJobFailed"
REDELIVERY = "SocratPrAgentWebhookRedeliveryFailed"
JOB_SIGNALS = (GENERIC, REDELIVERY)
MARKER = re.compile(r"^<!-- socrat-spi:([a-f0-9]{64}) -->$", re.MULTILINE)
SIGNAL = re.compile(
    r"^- \[([A-Za-z0-9_]+)\b[^\n\]]*\]"
    r"(?:\(https://[^\n)]+\.png\)[^\n]*?\[Open Grafana[^\n\]]*\])?"
    r"\(https://grafana\.socrat\.alchemmist\.xyz/d/alerts-",
    re.MULTILINE,
)
METRIC = re.compile(
    r"^- \[Prometheus metric query(?: \(\d+\))?\]"
    r"\(https://grafana\.socrat\.alchemmist\.xyz/explore\?([^\n)]+)\)",
    re.MULTILINE,
)
JOB = re.compile(
    r'kube_job_(?:status_failed|owner)\{namespace="([a-z0-9-]{1,63})",job_name="([a-z0-9.-]{1,253})"\}'
)
SEVERITY = re.compile(r"^\*\*Severity:\*\* (low|medium|high|critical|unknown)\b", re.MULTILINE)
STARTED = re.compile(r"^- Started: ([0-9T:.+-]+Z)$", re.MULTILINE)
SCOPE_WINDOW_SECONDS = 5400
Scope = tuple[str, str]


def _selectors(query: str) -> set[Scope]:
    """Use only standalone exact SPI Prometheus selectors, never narrative or rule text."""
    try:
        panes = parse_qs(query, max_num_fields=16).get("panes", [])
        if len(panes) != 1:
            return set()
        pane = json.loads(panes[0])["spi"]
        if pane["datasource"] != "prometheus":
            return set()
        return {
            (match[1], match[2])
            for item in pane["queries"]
            if item["datasource"]["uid"] == "prometheus" and (match := JOB.fullmatch(item["expr"]))
        }
    except (ValueError, KeyError, TypeError, RecursionError):
        return set()


def job_scope(body: str) -> Scope | None:
    """Keep an unambiguous exact Job name for diagnostics, not as proof of ownership."""
    scopes = {scope for query in METRIC.findall(body) for scope in _selectors(query)}
    return next(iter(scopes)) if len(scopes) == 1 else None


def _start(body: str) -> datetime | None:
    matches = STARTED.findall(body)
    if len(matches) == 1:
        try:
            return datetime.fromisoformat(matches[0])
        except ValueError:
            return None
    return None


def _rows(data: object) -> list[tuple[int, str]]:
    """Normalize a flat snapshot or gh --paginate --slurp pages in stable ID order."""
    if not isinstance(data, list) or not data:
        raise ValueError
    rows: dict[int, str] = {}
    for page in data if isinstance(data[0], list) else [data]:
        if not isinstance(page, list):
            raise TypeError
        for row in page:
            if not isinstance(row, dict) or not isinstance(row.get("body"), str):
                raise TypeError
            user = row.get("user")
            number = row.get("id")
            if type(number) is not int or number <= 0 or number in rows:
                msg = "INVALID_COMMENT_ID"
                raise ValueError(msg)
            trusted = (
                isinstance(user, dict)
                and user.get("login") == "socrat-steward[bot]"
                and user.get("type") == "Bot"
            )
            rows[number] = row["body"] if trusted else ""
    if not rows:
        raise ValueError
    return sorted(rows.items())


def replay(data: object) -> dict[str, object]:
    """Account for every comment and quantify repeated symptoms without inferring closures."""
    rows = _rows(data)
    comments: Counter[str] = Counter()
    severities: Counter[str] = Counter()
    markers: set[str] = set()
    reports: dict[str, Counter[Scope]] = {signal: Counter() for signal in JOB_SIGNALS}
    recovery: dict[str, Counter[Scope]] = {signal: Counter() for signal in JOB_SIGNALS}
    gaps: Counter[str] = Counter()
    histories: dict[tuple[str, Scope], list[datetime]] = defaultdict(list)
    for _, body in rows:
        resolved = body.startswith("## Incident resolved\n")
        if not resolved and not body.startswith("## Managed workstream\n"):
            comments["other"] += 1
            continue
        comments["recovery" if resolved else "report"] += 1
        keys = MARKER.findall(body)
        if len(keys) != 1:
            gaps["ambiguous_marker"] += 1
        elif keys[0] in markers:
            gaps["repeated_marker"] += 1
        else:
            markers.add(keys[0])
        if not resolved:
            severity = SEVERITY.findall(body)
            severities[severity[0] if len(severity) == 1 else "unknown"] += 1
        signal = SIGNAL.search(body)
        if not signal or signal[1] not in JOB_SIGNALS:
            continue
        family = signal[1]
        scope = job_scope(body)
        if scope is None:
            gaps[family + ("_recovery_scope" if resolved else "_report_scope")] += 1
            continue
        if resolved:
            recovery[family][scope] += 1
            continue
        reports[family][scope] += 1
        started = _start(body)
        if started is not None:
            histories[family, scope].append(started)
        else:
            gaps["missing_start"] += 1
    return {
        "comments": len(rows),
        "kinds": dict(comments),
        "severity": dict(severities),
        "unique_markers": len(markers),
        "gaps": dict(gaps),
        "report_scopes_in_both_families": len(reports[GENERIC].keys() & reports[REDELIVERY].keys()),
        "families": {
            key: _summary(key, reports[key], recovery[key], histories) for key in JOB_SIGNALS
        },
    }


def _summary(
    family: str,
    reports: Counter[Scope],
    recoveries: Counter[Scope],
    histories: dict[tuple[str, Scope], list[datetime]],
) -> dict[str, int]:
    """Count adjacent starts, including recurrences across recovery; never skip an event."""
    repeated = 0
    for scope in reports:
        starts = sorted(histories[family, scope])
        repeated += sum(
            (right - left).total_seconds() <= SCOPE_WINDOW_SECONDS
            for left, right in pairwise(starts)
        )
    largest = reports.most_common(1)
    return {
        "scoped_reports": reports.total(),
        "scoped_recoveries": recoveries.total(),
        "distinct_report_scopes": len(reports),
        "largest_scope_reports": largest[0][1] if largest else 0,
        "largest_scope_recoveries": recoveries[largest[0][0]] if largest else 0,
        "same_scope_adjacent_starts_within_90m": repeated,
    }


if __name__ == "__main__":
    try:
        output = replay(json.load(sys.stdin))
    except (TypeError, ValueError, OSError, RecursionError):
        sys.exit("Invalid or duplicate SPI snapshot rows; no replay result.")
    sys.stdout.write(json.dumps(output, sort_keys=True, indent=2) + "\n")
