# Not scheduled: Not yet scheduled: requires individual dependency/side-effect/platform review; not certified by this CI expansion.
"""Audit numeric Prometheus selectors without rewriting stored queries."""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("query_audit", ROOT / "scripts/otel-query-audit.py")
AUDIT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(AUDIT)


class QueryAuditTests(unittest.TestCase):
    """Prove review findings stay reports and stored queries are not rewritten."""

    def test_numeric_literals_are_reviewed_without_rewriting(self) -> None:
        """Flag a decimal bucket bound while leaving positive infinity unchanged."""
        result = AUDIT.audit_expression('sum(foo_bucket{le="1.0"})')
        assert result["findings"][0]["otlpCandidate"] == "1"
        assert not AUDIT.audit_expression('sum(foo_bucket{le="+Inf"})')["findings"]
        assert AUDIT.otlp_number("1e-05") == "0.00001"

    def test_stock_compatible_regex_accepts_both_numeric_spellings(self) -> None:
        """Accept integer and trailing-decimal spellings that name the same bound."""
        for number in ["1", "5", "30"]:
            expression = "sum(foo_bucket{le=~" + json.dumps(number + r"(\.0)?") + "})"
            assert not AUDIT.audit_expression(expression)["findings"]
        assert AUDIT.audit_expression(r'foo_bucket{le=~"1\\.0"}')["findings"]
        assert not AUDIT.compatible_numeric_regex(r"1000000(\.0)?")

    def test_dynamic_values_and_other_labels_are_not_rewritten(self) -> None:
        """Ignore template boundaries and labels that are not numeric dimensions."""
        result = AUDIT.audit_expression('foo{le="$boundary",instance="1.0"}')
        assert result["dynamicSelectorCount"] == 1
        assert not result["findings"]
        assert AUDIT.audit_expression('foo{role="1.0"}')["selectorCount"] == 0

    def test_embedded_grafana_json_in_rendered_configmap_is_audited(self) -> None:
        """Audit one embedded dashboard expression without copying its query text."""
        document = {
            "kind": "ConfigMap",
            "data": {
                "dashboard.json": json.dumps(
                    {"panels": [{"targets": [{"expr": 'foo_bucket{le="1.0"}'}]}]}
                )
            },
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "manifest.json"
            path.write_text(json.dumps(document))
            result = AUDIT.audit_files([path])
        assert result["expressionCount"] == 1
        assert result["reviewRequiredCount"] == 1
        assert not result["queriesAutomaticallyRewritten"]
        assert "foo_bucket" not in json.dumps(result)
