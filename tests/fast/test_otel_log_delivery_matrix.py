"""Offline checks for bounded native log-count selection; no network client."""

import importlib.util
import unittest
from pathlib import Path
from types import ModuleType
from typing import cast

import pytest

ROOT = Path(__file__).resolve().parents[2]


def module() -> ModuleType:
    """Test behavior for module."""
    spec = importlib.util.spec_from_file_location(
        "log_matrix", ROOT / "scripts/otel-log-delivery-matrix.py"
    )
    assert spec is not None
    assert spec.loader is not None
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


class LogDeliveryMatrixTests(unittest.TestCase):
    """Selector checks for metadata-only Loki count documents."""

    def test_only_bounded_native_count_queries_and_metadata(self) -> None:
        """Accept only one-hour count queries and return their vector rows."""
        helper = module()
        assert all(
            "count_over_time" in query and "[1h]" in query for query in helper.QUERIES.values()
        )
        document = {
            "status": "success",
            "data": {
                "resultType": "vector",
                "result": [
                    {
                        "metric": {
                            "k8s_namespace_name": "llm",
                            "audit_pod": "open-webui-123",
                            "audit_container": "open-webui",
                        },
                        "value": [1, "36"],
                    }
                ],
            },
        }
        data = cast("dict[str, object]", document["data"])
        assert helper.select_counts(document) == data["result"]

    def test_partial_results_and_non_finite_counts_rejected(self) -> None:
        """Reject partial responses and non-finite or negative counts."""
        helper = module()
        for value in ["NaN", "inf", "-1"]:
            with pytest.raises(ValueError, match=r"Native count query|Invalid log count"):
                helper.select_counts(
                    {
                        "status": "success",
                        "data": {
                            "resultType": "vector",
                            "result": [{"metric": {}, "value": [1, value]}],
                        },
                    }
                )
        with pytest.raises(ValueError, match="partial"):
            helper.select_counts(
                {
                    "status": "success",
                    "warnings": ["partial"],
                    "data": {"resultType": "vector"},
                }
            )

    def test_unexpected_body_or_attribute_label_rejected(self) -> None:
        """Reject log bodies and labels outside the metadata allowlist."""
        for labels in [
            {"body": "private"},
            {"service_name": "https://user:password@example.invalid"},
        ]:
            with pytest.raises(ValueError, match="Unexpected metadata label or value"):
                module().select_counts(
                    {
                        "status": "success",
                        "data": {
                            "resultType": "vector",
                            "result": [{"metric": labels, "value": [1, "1"]}],
                        },
                    }
                )


def test_host_partitions_share_a_timestamp_and_include_unknown_hosts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep exact node selectors, a disjoint remainder and a single observation time."""
    import io
    import json
    import urllib.parse
    from unittest.mock import Mock

    helper = module()
    monkeypatch.setattr(helper.os, "geteuid", lambda: 0)
    monkeypatch.setattr(helper.os, "umask", lambda _: None)
    monkeypatch.setattr(helper.ssl, "create_default_context", Mock())
    opener = Mock()
    monkeypatch.setattr(helper.urllib.request, "build_opener", lambda *args: opener)
    payload = {
        "status": "success",
        "data": {"resultType": "vector", "result": [{"metric": {}, "value": [1, "1"]}]},
    }
    opener.open.side_effect = lambda *a, **k: io.BytesIO(json.dumps(payload).encode())
    output = tmp_path / "matrix.json"
    helper.run(output)
    calls = [urllib.parse.urlsplit(c.args[0]) for c in opener.open.call_args_list]
    assert len(calls) == 8
    assert {c.netloc for c in calls} == {
        "otel-loki.cattle-monitoring-system.svc.cluster.local:3100"
    }
    queries = [urllib.parse.parse_qs(c.query) for c in calls]
    assert len({q["time"][0] for q in queries}) == 1
    names = [f"socrat-{i}" for i in range(6)]
    for i, name in enumerate(names):
        assert '{host_name="' + name + '"}' in queries[i + 1]["query"][0]
    assert '{host_name!="",host_name!~"' + "|".join(names) + '"}' in queries[-1]["query"][0]
    assert len(json.loads(output.read_text())["hostUnits"]) == 7
    monkeypatch.setattr(helper, "MAX_SERIES", 6)
    with pytest.raises(ValueError, match="Combined"):
        helper.run(tmp_path / "failed.json")
    assert not (tmp_path / "failed.json").exists()
