"""Tests for Grafana alert link resolution."""

import importlib.util
import unittest
from pathlib import Path
from urllib.parse import unquote

import pytest

MODULE_PATH = (
    Path(__file__).resolve().parents[2]
    / "ansible/roles/monitoring_k3s/files/resolve_alert_links.py"
)
SPEC = importlib.util.spec_from_file_location("resolve_alert_links", MODULE_PATH)
if SPEC is None or SPEC.loader is None:
    failure = "alert link resolver module missing for test"
    raise SystemExit(failure)
LINKS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(LINKS)

RULE = {
    "name": "SocratNodeResourceContention",
    "type": "alerting",
    "query": (
        'socrat:node_pressure_waiting:ratio5m{resource="cpu"} > 0.25 or '
        'socrat:node_pressure_waiting:ratio5m{resource=~"memory|io"} > 0.1'
    ),
    "labels": {"severity": "warning"},
    "annotations": {
        "description": (
            "Node {{ $labels.node }} has sustained {{ $labels.resource }} PSI some "
            "pressure for 10m: above 50% for CPU or 25% for memory or I/O, "
            "averaged over 5m. This measures time with at least one stalled "
            "task, not resource utilization or Kubernetes eviction pressure."
        ),
        "rancher_url": (
            "https://rancher.socrat.alchemmist.xyz/dashboard/c/local/explorer/"
            "node/{{ $labels.node }}"
        ),
        "summary": "Tasks are persistently waiting for a node resource.",
    },
}


JS_HASH_EMOJI = 1772899
JS_HASH_HELLO_WORLD = 1794106052
DISTINCT_ALERT_LINKS = 3


class AlertLinksTest(unittest.TestCase):
    """Check the grafana alert link helper's rule fingerprints.

    Topic 0fd62090 changed the annotation (part of the hash),
    leaving its golden stale; the fixed definition is not a
    claim about the current live rules API.
    """

    def test_known_native_definition_fingerprint(self) -> None:
        """Pin the native definition fingerprint of the known rule."""
        assert LINKS.rule_hash(RULE) == "-381316856"

    def test_runtime_state_does_not_change_url(self) -> None:
        """Ignore runtime state when fingerprinting a rule."""
        changed = dict(RULE, state="firing", alerts=[{"value": "100"}], lastEvaluation="now")
        assert LINKS.rule_hash(RULE) == LINKS.rule_hash(changed)

    def test_expression_change_changes_fingerprint(self) -> None:
        """Treat expression changes as fingerprint changes only with provenance."""
        assert LINKS.rule_hash(RULE) != LINKS.rule_hash(dict(RULE, query="up == 0"))
        assert LINKS.rule_hash(RULE, primary=True) == LINKS.rule_hash(
            dict(RULE, query="up == 0"), primary=True
        )

    def test_javascript_utf16_hash(self) -> None:
        """Match the JavaScript string hash over UTF-16 code units."""
        assert LINKS.js_hash("😀") == JS_HASH_EMOJI
        assert LINKS.js_hash("hello world") == JS_HASH_HELLO_WORLD

    def test_native_escaping(self) -> None:
        """Escape file and group names the same way as upstream."""
        group = {"file": "/etc/rules/a.yaml", "name": "group$one"}
        url = LINKS.rule_url(group, RULE)
        assert "pri$Prometheus$\x1fetc\x1frules\x1fa.yaml$group_DOLLAR_one$" in unquote(url)
        assert url.endswith("%24-381316856/view")

    def test_grouped_selectors_keep_severity_variants_and_ignore_other_metrics(
        self,
    ) -> None:
        """Keep severity variants and ignore metrics that are not ALERTS."""
        other = dict(RULE, name="Other", labels={"severity": "critical"})
        warning = dict(other, labels={"severity": "warning"})
        dashboard = {
            "panels": [
                {
                    "id": 1,
                    "targets": [
                        {
                            "expr": (
                                'ALERTS{alertname=~"SocratNodeResourceContention|Other"} or '
                                'ALERTS{alertname="Other"} or up{alertname="Unrelated"}'
                            )
                        },
                    ],
                }
            ]
        }
        response = {
            "data": {"groups": [{"name": "group", "file": "/x", "rules": [RULE, other, warning]}]}
        }
        links = LINKS.resolve(dashboard, response, {})["nodeAlertLinks"]["1"]
        assert len(links) == DISTINCT_ALERT_LINKS
        assert len({link["url"] for link in links}) == DISTINCT_ALERT_LINKS
        assert "Other · critical" in [link["title"] for link in links]

    def test_missing_rule_fails_instead_of_incomplete_links(self) -> None:
        """Fail instead of rendering incomplete links for missing rules."""
        dashboard = {"panels": [{"id": 2, "targets": [{"expr": 'ALERTS{alertname="Missing"}'}]}]}
        with pytest.raises(ValueError, match="Missing"):
            LINKS.resolve(dashboard, {"data": {"groups": []}}, {})

    def test_convergence_rejects_old_expression_and_accepts_current(self) -> None:
        """Refuse stale rule expressions during convergence."""
        group = {
            "name": "group",
            "file": "/rules/ns-resource-uid.yaml",
            "rules": [RULE],
        }
        expected = [("ns-resource-uid.yaml", "group", RULE)]
        LINKS.require_convergence({"data": {"groups": [group]}}, expected)
        stale = dict(group, rules=[dict(RULE, query="up == 0")])
        with pytest.raises(ValueError, match="current rule definitions"):
            LINKS.require_convergence({"data": {"groups": [stale]}}, expected)

    def test_convergence_checks_annotations_and_resource_uid(self) -> None:
        """Check annotations and the resource UID during convergence."""
        expected = [("ns-resource-uid.yaml", "group", RULE)]
        for rule, filename in [
            (dict(RULE, annotations={}), "ns-resource-uid.yaml"),
            (RULE, "ns-resource-old.yaml"),
        ]:
            group = {"name": "group", "file": "/rules/" + filename, "rules": [rule]}
            with pytest.raises(
                ValueError, match=r"^Prometheus has not loaded current rule definitions"
            ):
                LINKS.require_convergence({"data": {"groups": [group]}}, expected)

    def test_expected_rule_formatting_is_cached(self) -> None:
        """Cache formatted expressions by their raw text."""
        rule = {
            "alert": RULE["name"],
            "expr": "(up > 0)",
            "labels": RULE["labels"],
            "annotations": RULE["annotations"],
        }
        resources = {
            "items": [
                {
                    "metadata": {"name": "resource", "namespace": "ns", "uid": "uid"},
                    "spec": {"groups": [{"name": "group", "rules": [rule, rule]}]},
                }
            ]
        }
        dashboard = {
            "panels": [
                {
                    "id": 1,
                    "targets": [{"expr": 'ALERTS{alertname="SocratNodeResourceContention"}'}],
                }
            ]
        }
        calls: list[str] = []

        def formatter(expression: str) -> str:
            """Format one expression while recording every raw call."""
            calls.append(expression)
            return "up > 0"

        expected = LINKS.expected_rules(dashboard, resources, formatter)
        assert calls == ["(up > 0)"]
        assert expected[0][0] == "ns-resource-uid.yaml"
        assert expected[0][2]["query"] == "up > 0"

    def test_overview_service_links_preserve_other_panel_navigation(self) -> None:
        """Scope service links to matching panels only."""
        service = dict(RULE, name="SocratServiceBlogUnavailable")
        dashboard = {
            "panels": [
                {
                    "id": 5,
                    "targets": [{"expr": 'ALERTS{alertname="SocratNodeResourceContention"}'}],
                },
                {"id": 17, "targets": [{"expr": 'ALERTS{alertname=~"$alert_name"}'}]},
                {
                    "id": 301,
                    "targets": [
                        {
                            "expr": (
                                'ALERTS{alertname="SocratServiceBlogUnavailable",service_id="blog"}'
                            )
                        }
                    ],
                },
            ]
        }
        response = {
            "data": {
                "groups": [
                    {
                        "name": "services",
                        "file": "/rules/services.yaml",
                        "rules": [service],
                    }
                ]
            }
        }
        result = LINKS.resolve(dashboard, response, {}, "overviewAlertLinks", "SocratService")
        assert set(result) == {"overviewAlertLinks"}
        assert set(result["overviewAlertLinks"]) == {"301"}
        assert "SocratServiceBlogUnavailable" in result["overviewAlertLinks"]["301"][0]["url"]

    def test_generic_alert_regex_is_not_a_literal_rule_name(self) -> None:
        """Do not treat a generic regex as a literal rule name."""
        panel = {
            "targets": [{"expr": 'ALERTS{alertname=~".*"} or ALERTS{alertname=~"SocratService.*"}'}]
        }
        assert LINKS.panel_rules(panel) == set()

    def test_expected_rules_apply_same_service_filter(self) -> None:
        """Apply the same service filter while discovering rules."""
        service = {"alert": "SocratServiceBlogUnavailable", "expr": "up == 0"}
        resources = {
            "items": [
                {
                    "metadata": {"name": "resource", "namespace": "ns", "uid": "uid"},
                    "spec": {"groups": [{"name": "group", "rules": [service]}]},
                }
            ]
        }
        dashboard = {
            "panels": [
                {
                    "id": 301,
                    "targets": [
                        {
                            "expr": (
                                'ALERTS{alertname="SocratServiceBlogUnavailable"} or '
                                'ALERTS{alertname="Other"}'
                            )
                        }
                    ],
                }
            ]
        }
        expected = LINKS.expected_rules(
            dashboard, resources, lambda expression: expression, "SocratService"
        )
        assert [rule["name"] for _, _, rule in expected] == ["SocratServiceBlogUnavailable"]

    def test_query_normalization(self) -> None:
        """Normalize comments and formatting before comparing queries."""
        assert LINKS.query_fingerprint('(up{foo="bar",} > 0) # comment') == LINKS.query_fingerprint(
            'up{foo="bar"}>0'
        )


if __name__ == "__main__":
    unittest.main()
