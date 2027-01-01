"""Offline safety invariants for the shadow incident policy."""

import sys
import unittest
from pathlib import Path
from typing import Literal, cast

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))

from incident_shadow import (
    Decision,
    Evidence,
    Intent,
    Observation,
    Placement,
    PodSymptom,
    classify,
    recipient_replay,
    related_pod,
    replay,
    summarize,
)


class ShadowTests(unittest.TestCase):
    """Check offline incident decisions."""

    def test_precedence(self) -> None:
        """Check precedence."""
        for name in ["Watchdog", "KubePodNotReady", "Unregistered"]:
            assert classify(name, "critical").priority == "P1"
            assert classify(name, "warning", Evidence(integrity_risk=True)).priority == "P0"
        assert classify("Unregistered", "warning").priority == "review"
        assert classify("RabbitMQDeliveryStale", "warning").reason == "schedule"

    def test_independent_impact(self) -> None:
        """Check independent impact."""
        for seconds, failures, empty, expected in [
            (119, 2, True, "P2"),
            (120, 1, False, "P2"),
            (120, 1, True, "P1"),
            (120, 2, False, "P1"),
        ]:
            facts = Evidence(
                service="dns",
                confirmed_seconds=seconds,
                independent_failures=failures,
                no_capacity=empty,
            )
            assert classify("TargetDown", "warning", facts).priority == expected
        facts = Evidence(service="dns", blind_seconds=301)
        assert classify("TargetDown", "warning", facts).reason == "critical-visibility-lost"

    def test_no_name_or_time_only_correlation(self) -> None:
        """Check no name or time only correlation."""
        placement = Placement("c", "p", "n", 100, 500)
        sample: PodSymptom = {
            "cluster": "c",
            "pod_uid": "p",
            "node_uid": "n",
            "node_start": 300,
            "node_end": 520,
            "pod_start": 300,
            "priority": "P2",
        }
        assert related_pod(placement, **sample)
        changes: list[dict[str, object]] = [
            {"cluster": "b"},
            {"pod_uid": ""},
            {"node_uid": "new"},
            {"priority": "P1"},
            {"pod_start": 179},
            {"pod_start": 500},
        ]
        for change in changes:
            assert not related_pod(placement, **cast("PodSymptom", {**sample, **change}))

    def test_replay(self) -> None:
        """Check replay."""

        def event(
            at: int,
            state: Literal["firing", "healthy", "unknown"] = "firing",
            priority: str = "P1",
            episode: str = "a",
        ) -> Observation:
            return Observation(episode, at, state, Decision(priority, "test"))

        events = [
            event(0, priority="P2"),
            event(1),
            event(1),
            event(2),
            event(3, priority="P0"),
            event(4, priority="P0"),
            event(5, "healthy"),
            event(65, "unknown"),
        ]
        events.extend(event(t, "healthy") for t in range(125, 426, 60))
        events.extend([event(430), event(431, episode="b"), event(420, "healthy")])
        assert replay(events) == [
            "timeline",
            "open",
            "ignored",
            "timeline",
            "escalate",
            "timeline",
            "recovering",
            "unknown",
        ] + ["recovering"] * 5 + ["resolve", "ignored", "open", "ignored"]

    def test_no_payload_output(self) -> None:
        """Check no payload output."""
        alert = {
            "labels": {"alertname": "Watchdog", "severity": "none", "pod": "private"},
            "status": {"state": "active"},
        }
        result = summarize([alert, alert | {"status": {"state": "suppressed"}}])
        assert result["label_only"] == {"Info": 1}
        assert "private" not in str(result)

    def test_subscription_and_burst(self) -> None:
        """Check subscription and burst."""
        archive = [Intent(str(i), i, "P1", "open") for i in range(83)]
        events = [Intent(str(i), i, "P1", "open") for i in range(100, 105)]
        events.extend(
            [
                Intent("104", 105, "P0", "escalate"),
                Intent("104", 106, "P0", "escalate"),
                Intent("new", 704, "P1", "open"),
                Intent("later", 705, "P0", "open"),
            ]
        )
        effects = recipient_replay(archive + events, 90, 705)
        assert effects == ["skip"] * 83 + ["push-P1"] * 3 + [
            "push-burst",
            "edit-burst",
            "push-P0",
            "skip",
            "push-P1",
            "skip",
        ]
