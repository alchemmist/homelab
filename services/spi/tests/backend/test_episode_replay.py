"""Synthetic offline review fixtures: no raw reports or production service calls."""

import json
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlencode

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
if TYPE_CHECKING:
    from services.spi.backend.episode_policy import MAX_EPISODE_SECONDS, Observation, simulate
    from services.spi.backend.episode_replay import GENERIC, REDELIVERY, job_scope, replay
else:
    from episode_policy import MAX_EPISODE_SECONDS, Observation, simulate
    from episode_replay import GENERIC, REDELIVERY, job_scope, replay

FIRST = Observation(
    "f1",
    "a",
    100,
    "firing",
    "medium",
    "cluster",
    "test",
    GENERIC,
    "owner",
    "job",
    "exit-1",
    "exception-a",
    "impact-a",
)
NEXT = replace(FIRST, marker="f2", episode="b", observed=110)
END = replace(FIRST, marker="r1", status="resolved", observed=120)


def _link(name: str) -> str:
    query = {
        "datasource": {"uid": "prometheus"},
        "expr": 'kube_job_owner{namespace="test",job_name="' + name + '"}',
    }
    pane = {"spi": {"datasource": "prometheus", "queries": [query]}}
    url = "https://grafana.socrat.alchemmist.xyz/explore?" + urlencode({"panes": json.dumps(pane)})
    return f"- [Prometheus metric query (2)]({url})"


def _row(number: int, signal: str, *, captured: bool = False) -> dict[str, object]:
    target = "https://grafana.socrat.alchemmist.xyz/d/alerts-test/_"
    graph = f"- [{signal} (capture unavailable)]({target})"
    if captured:
        graph = f"- [{signal} (PNG)](https://example.invalid/a.png) — [Open Grafana]({target})"
    return {
        "user": {"type": "Bot", "login": "socrat-steward[bot]"},
        "id": number,
        "body": "\n".join(
            [
                "## Managed workstream",
                "**Severity:** high",
                "- Started: 2026-12-01T10:00:00Z",
                f"<!-- socrat-spi:{number:064x} -->",
                graph,
                _link("private-sample"),
            ]
        ),
    }


class ReplayTests(unittest.TestCase):
    """Separate report-level attribution from proof of event identity."""

    def test_paginated_counts_do_not_leak_scope_or_marker(self) -> None:
        """Accept captured and missing graph variants, but emit only counters."""
        one, two = _row(1, GENERIC), _row(2, REDELIVERY, captured=True)
        result = replay([[two], [one]])
        assert result == replay([one, two])
        assert result["report_scopes_in_both_families"] == 1
        assert result["severity"] == {"high": 2}
        assert "private-sample" not in json.dumps(result)
        assert "0000000000" not in json.dumps(result)

    def test_ambiguous_names_and_untrusted_comments(self) -> None:
        """Reject conflicting scopes, malformed panes, fake headers and duplicate pages."""
        assert job_scope(_link("one") + "\n" + _link("two")) is None
        assert job_scope(_link("one").replace("panes=", "panes=%xx")) is None
        assert job_scope(_link("one").replace("grafana.socrat", "other.socrat")) is None
        row = _row(1, GENERIC)
        assert replay([{**row, "user": {}}])["kinds"] == {"other": 1}
        with pytest.raises(ValueError, match="INVALID_COMMENT_ID"):
            replay([row, row])

    def test_repeated_delivery_and_bounded_grouping(self) -> None:
        """Drop only exact redelivery; keep every underlying event in the ledger."""
        later = replace(NEXT, marker="f3", episode="c", observed=100 + MAX_EPISODE_SECONDS)
        ledger = simulate([FIRST, FIRST, NEXT, later])
        assert [x.action for x in ledger] == ["analyze", "duplicate", "timeline", "analyze"]
        assert ledger[2].anchor == FIRST.marker
        with pytest.raises(ValueError, match="CONFLICTING_MARKER"):
            simulate([FIRST, replace(FIRST, severity="critical")])

    def test_changed_facts_and_urgent_events_always_get_analysis(self) -> None:
        """Do not group a new owner, new Job, changed impact, escalation or missing evidence."""
        for value in ("different", ""):
            for changed in (
                replace(NEXT, cluster=value),
                replace(NEXT, namespace=value),
                replace(NEXT, owner_uid=value),
                replace(NEXT, job_uid=value),
                replace(NEXT, family=value),
                replace(NEXT, failure_mode=value),
                replace(NEXT, impact_digest=value),
                replace(NEXT, evidence_digest=value),
            ):
                assert simulate([FIRST, changed])[-1].action == "analyze"
        for severity in ("high", "critical", "unknown"):
            events = [replace(item, severity=severity) for item in (FIRST, NEXT)]
            assert all(item.action == "analyze" for item in simulate(events))

    def test_late_recovery_does_not_close_newer_failure(self) -> None:
        """Recover by original episode even if the resolution lacks owner fields."""
        changed = replace(NEXT, evidence_digest="exception-b")
        later = replace(changed, marker="f3", episode="c", observed=130)
        ledger = simulate([FIRST, changed, replace(END, job_uid=""), later])
        assert ledger[-1].anchor == changed.marker
        assert ledger[-1].action == "timeline"
        assert ledger[-2].anchor == FIRST.marker
        assert simulate([FIRST, END, later])[-1].action == "analyze"
        assert [x.action for x in simulate([END, FIRST, NEXT])] == [
            "unmatched_recovery",
            "analyze",
            "analyze",
        ]

    def test_recovery_for_member_and_redelivery_keep_original_anchor(self) -> None:
        """A repeated member retains the analysis link and recovery prevents a stale merge."""
        recovered = replace(END, episode=NEXT.episode, job_uid="")
        later = replace(NEXT, marker="f3", episode="c", observed=130)
        ledger = simulate([FIRST, NEXT, NEXT, recovered, later])
        assert [x.anchor for x in ledger] == ["f1", "f1", "f1", "f1", "f3"]
        assert ledger[-1].action == "analyze"

    def test_closed_episode_firing_preserves_newer_anchor(self) -> None:
        """Keep a late firing visible without displacing a newer active analysis."""
        late = replace(FIRST, marker="late")
        later = replace(NEXT, marker="f3", episode="c", observed=130)
        ledger = simulate([FIRST, END, NEXT, late, later])
        assert ledger[-2].action == "analyze"
        assert ledger[-2].anchor == late.marker
        assert ledger[-1].action == "timeline"
        assert ledger[-1].anchor == NEXT.marker
