"""Redaction and sampling checks for the Socrat alert audit."""

from unittest.mock import patch

from scripts.alert_audit import Group, Rule, history, inventory
from scripts.alert_node_preview import preview


def test_inventory_does_not_export_expressions() -> None:
    source = "monitoring-test"
    rule: Rule = {
        "name": "Test",
        "query": "private",
        "labels": {"severity": "warning", "instance": "private"},
        "duration": 60,
        "health": "ok",
    }
    group: Group = {
        "file": source + "-12345678-0000-0000-0000-000000000000.yaml",
        "name": "test",
        "interval": 30,
        "rules": [rule],
    }
    (row,) = inventory([group], {source: "owner"})
    assert row[:2] == ("owner", source)
    assert "private" not in str(row)


def test_history_separates_no_data_failure_and_samples() -> None:
    result = {"result": [{"metric": {"alertname": "Test"}, "values": [[100, "2"], [400, "3"]]}]}
    with patch(
        "scripts.alert_audit.get",
        side_effect=[result, ValueError(), {"result": []}, result],
    ) as query:
        (day,) = history("thanos-query", 1, 86400)
        assert day["firing"] == {"peak": 3, "series_samples": {"Test": 5}}
        assert day["watchdog"] == "unknown"
        assert day["webhook_attempts"] is None
        assert query.call_args.kwargs["partial_response"] == "false"


def test_node_projection_keeps_six_unassigned_separate() -> None:
    def alert(name: str, **labels: str) -> dict[str, dict[str, str]]:
        return {
            "labels": {
                "alertname": name,
                "severity": "warning",
                "prometheus": "a",
                **labels,
            },
            "status": {"state": "active"},
        }

    root = alert("KubeNodeNotReady", node="n")
    alerts = [root] + [alert("KubePodNotReady", namespace="ns", pod=str(i)) for i in range(37)]
    pods = {("ns", str(i)): "n" for i in range(31)}
    result = preview(alerts, pods)
    assert result["candidate_cards"][0]["pod_warnings"] == 31
    assert result["independent_pod_signals"] == 6
    assert not preview([*alerts, root], pods)["candidate_cards"]
    assert not preview(alerts[1:], pods)["candidate_cards"]
