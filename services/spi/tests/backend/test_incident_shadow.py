"""Offline safety invariants for the shadow incident policy."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))

from incident_shadow import (
    Decision,
    Evidence,
    Intent,
    Observation,
    Placement,
    classify,
    recipient_replay,
    related_pod,
    replay,
    summarize,
)


class ShadowTests(unittest.TestCase):
    def test_precedence(self):
        for name in ["Watchdog", "KubePodNotReady", "Unregistered"]:
            self.assertEqual(classify(name, "critical").priority, "P1")
            self.assertEqual(
                classify(name, "warning", Evidence(integrity_risk=True)).priority, "P0"
            )
        self.assertEqual(classify("Unregistered", "warning").priority, "review")
        self.assertEqual(
            classify("RabbitMQDeliveryStale", "warning").reason, "schedule"
        )

    def test_independent_impact(self):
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
            self.assertEqual(
                classify("TargetDown", "warning", facts).priority, expected
            )
        facts = Evidence(service="dns", blind_seconds=301)
        self.assertEqual(
            classify("TargetDown", "warning", facts).reason, "critical-visibility-lost"
        )

    def test_no_name_or_time_only_correlation(self):
        placement = Placement("c", "p", "n", 100, 500)
        sample = {
            "cluster": "c",
            "pod_uid": "p",
            "node_uid": "n",
            "node_start": 300,
            "node_end": 520,
            "pod_start": 300,
            "priority": "P2",
        }
        self.assertTrue(related_pod(placement, **sample))
        for change in [
            {"cluster": "b"},
            {"pod_uid": ""},
            {"node_uid": "new"},
            {"priority": "P1"},
            {"pod_start": 179},
            {"pod_start": 500},
        ]:
            self.assertFalse(related_pod(placement, **(sample | change)))

    def test_replay(self):
        def event(at, state="firing", priority="P1", episode="a"):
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
        self.assertEqual(
            replay(events),
            [
                "timeline",
                "open",
                "ignored",
                "timeline",
                "escalate",
                "timeline",
                "recovering",
                "unknown",
            ]
            + ["recovering"] * 5
            + ["resolve", "ignored", "open", "ignored"],
        )

    def test_no_payload_output(self):
        alert = {
            "labels": {"alertname": "Watchdog", "severity": "none", "pod": "private"},
            "status": {"state": "active"},
        }
        result = summarize([alert, alert | {"status": {"state": "suppressed"}}])
        self.assertEqual(result["label_only"], {"Info": 1})
        self.assertNotIn("private", str(result))

    def test_subscription_and_burst(self):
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
        self.assertEqual(
            effects,
            ["skip"] * 83
            + ["push-P1"] * 3
            + ["push-burst", "edit-burst", "push-P0", "skip", "push-P1", "skip"],
        )
