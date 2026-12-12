"""Human evidence navigation and snapshots, no live observability or inference.

The fair budget spreads twelve artifacts under the reviewed 360k
ceiling. Spool permission pins: the tight fsgroup mode stays, a
world-open mode is rejected as-is instead of being silently repaired,
and group+world bits must be absent after repair. The telemetry probe
window is bounded: a failed legend probe adds no live calls.
"""

import json
import os
import pathlib
import stat
import sys
import unittest
from typing import TYPE_CHECKING, cast
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "backend"))
import graph_evidence as graphs
import pytest

if TYPE_CHECKING:
    import services.spi.tests.backend.test_graph_evidence as fixture
    from services.spi.backend.core import Failure
    from services.spi.backend.evidence_bundle import (
        prepare_bundle,
        storage_markdown,
        storage_objects,
    )
else:
    import test_graph_evidence as fixture
    from core import Failure
    from evidence_bundle import (
        prepare_bundle,
        storage_markdown,
        storage_objects,
    )

if TYPE_CHECKING:
    from services.spi.backend.evidence_bundle import (
        grafana_panel_url,
        navigation_markdown,
    )
else:
    from evidence_bundle import grafana_panel_url, navigation_markdown
from graph_contract import GraphError
from telemetry import TelemetryCollector, grafana_explore_url
from test_triage import event

FAIR_LOG_ARTIFACTS = 12
FAIR_STORED_CHAR_CAP = 360000
TIGHT_SPOOL_MODE = 0o770
OPEN_SPOOL_MODE = 0o777
GROUP_WORLD_BITS = 0o77
MAX_TELEMETRY_REQUESTS = 10


class NavigationTests(unittest.TestCase):
    """Tests for published navigation links and bounded artifacts."""

    def test_s3_path_publishes_collected_explore_links_and_explicit_gaps(self) -> None:
        """The S3 markdown publishes explore links plus explicit capture gaps."""
        url = grafana_explore_url(
            "https://grafana.socrat.alchemmist.xyz", "loki", '{namespace="api"}', 100, 200, "expr"
        )
        b = prepare_bundle(
            event(),
            {"missing": [{"source": "graphs", "reason": "GRAPH_CAPTURE_FAILED"}]},
            [
                {
                    "name": "logs.json",
                    "content": {"response": {"status": "success", "data": {"result": []}}},
                }
            ],
            [{"title": "Loki logs", "url": url}],
        )
        text = storage_markdown(storage_objects(b))
        assert url in text
        assert "GRAPH_CAPTURE_FAILED" in text
        assert "logs.json" in text
        assert "sign" in text.lower()
        panes = cast("dict[str, object]", json.loads(parse_qs(urlsplit(url).query)["panes"][0]))
        spi = cast("dict[str, object]", panes["spi"])
        assert spi["range"] == {"from": "100000", "to": "200000"}

    def test_navigation_rejects_external_origin_userinfo_fragment_and_host_suffix(
        self,
    ) -> None:
        """External origins, userinfo, fragments and host suffixes never render."""
        for url in (
            "https://evil.example/explore?x=1",
            "https://grafana.socrat.alchemmist.xyz.evil/explore?x=1",
            "https://user@grafana.socrat.alchemmist.xyz/explore?x=1",
            "https://grafana.socrat.alchemmist.xyz/explore?x=1#bad",
            "https://grafana.socrat.alchemmist.xyz/explore?x=1) [bad](https://evil.example)",
            "https://grafana.socrat.alchemmist.xyz/explore?x=1\nbad",
        ):
            assert "](" + url + ")" not in navigation_markdown(
                {"links": [{"title": "bad", "url": url}]}
            )

    def test_malformed_url_does_not_hide_valid_navigation(self) -> None:
        """Report a malformed URL as omitted and still publish the valid link after it."""
        good = "https://grafana.socrat.alchemmist.xyz/explore?x=1"
        text = navigation_markdown(
            {"links": [{"url": 42}, {"url": None}, {"title": "Good", "url": good}]}
        )
        assert "[Good](" + good + "&forceLogin=true)" in text
        assert "2 navigation links omitted" in text

    def test_panel_url_keeps_absolute_png_range_and_variables(self) -> None:
        """Panel URLs keep the absolute PNG range and rendered variables."""
        source = {
            "dashboard_uid": "api-panel",
            "panel_id": 12,
            "variables": {"namespace": "api", "node": "a b"},
            "from_ms": 100000,
            "to_ms": 200000,
        }
        q = parse_qs(urlsplit(grafana_panel_url(source)).query)
        assert q["from"] == ["100000"]
        assert q["to"] == ["200000"]
        assert q["viewPanel"] == ["12"]
        assert q["var-node"] == ["a b"]
        assert q["forceLogin"] == ["true"]

    def test_oversize_json_is_a_valid_explicit_envelope_not_chopped_json(self) -> None:
        """Oversize JSON becomes a bounded explicit envelope, never chopped JSON."""
        b = prepare_bundle(
            event(), {}, [{"name": "logs.json", "content": {"lines": ["x" * 10000] * 30}}]
        )
        for _key, raw in storage_objects(b):
            assert json.loads(raw) is not None
        manifest = cast("dict[str, object]", b["manifest"])
        artifacts = cast("list[dict[str, object]]", manifest["artifacts"])
        assert artifacts[0]["truncated"]
        value = json.loads(storage_objects(b)[1][1])
        assert value["representation"] == "bounded_json_excerpt"
        assert "sanitized_sha256" in value

    def test_fair_budget_keeps_later_logs_parseable_and_redacts_response(self) -> None:
        """The fair budget keeps later logs parseable and redacts responses."""
        rows = [
            {
                "name": "logs-" + str(i) + ".json",
                "content": {"password": "private-value", "lines": ["x" * 90000]},
            }
            for i in range(FAIR_LOG_ARTIFACTS)
        ]
        b = prepare_bundle(event(), {}, rows)
        objects = storage_objects(b)
        manifest = cast("dict[str, object]", b["manifest"])
        artifacts = cast("list[dict[str, object]]", manifest["artifacts"])
        assert len(artifacts) == FAIR_LOG_ARTIFACTS
        for _key, raw in objects:
            json.loads(raw)
            assert b"private-value" not in raw
        stored_chars = (cast("int", record["stored_chars"]) for record in artifacts)
        assert sum(stored_chars) <= FAIR_STORED_CHAR_CAP


class PrivateSpoolTests(unittest.TestCase):
    """Tests for the private graph spool permissions and window links.

    The fixture attributes are declared at class level so the shared
    GraphEvidenceTests fixtures type-check.
    """

    event: dict[str, object]
    raw: bytes
    client: Mock

    setUp = fixture.GraphEvidenceTests.setUp

    def test_fsgroup_modes_are_tightened_without_re_render_or_content_change(self) -> None:
        """Fsgroup modes tighten without re-render or content change."""
        captured, _ = graphs.collect(self.event, self.client)
        ref = cast("dict[str, str]", captured[0]["reference"])
        root = graphs.ARTIFACT_ROOT
        d = root / ref["event_key"]
        png = d / (ref["render_digest"] + ".png")
        root.chmod(0o2770)
        d.chmod(0o2770)
        (d / "capture.json").chmod(0o660)
        png.chmod(0o660)
        again, missing = graphs.collect(self.event, self.client)
        assert not missing
        assert again == captured
        assert self.client.render.call_count == 1
        assert graphs.read_artifact(ref) == self.raw
        for path in (root, d, d / "capture.json", png):
            assert stat.S_IMODE(path.stat().st_mode) & GROUP_WORLD_BITS == 0

    def test_world_access_is_rejected_not_silently_repaired(self) -> None:
        """World-accessible spools are rejected, never silently repaired."""
        root = graphs.ARTIFACT_ROOT
        root.mkdir()
        root.chmod(OPEN_SPOOL_MODE)
        with pytest.raises(GraphError):
            graphs.collect(self.event, self.client)
        assert stat.S_IMODE(root.stat().st_mode) == OPEN_SPOOL_MODE
        self.client.render.assert_not_called()

    def test_foreign_group_access_is_rejected(self) -> None:
        """Foreign-group directories are rejected untouched."""
        root = graphs.ARTIFACT_ROOT
        root.mkdir()
        root.chmod(TIGHT_SPOOL_MODE)
        with (
            patch.object(graphs.os, "getegid", return_value=os.getegid() + 1),
            pytest.raises(GraphError),
        ):
            graphs.collect(self.event, self.client)
        assert stat.S_IMODE(root.stat().st_mode) == TIGHT_SPOOL_MODE

    def test_png_and_dashboard_links_use_the_same_captured_window(self) -> None:
        """PNG and dashboard links stay on the single captured window."""
        captured, missing = graphs.collect(self.event, self.client)
        b = graphs.attach(prepare_bundle(self.event, {}, []), captured, missing)
        text = storage_markdown(storage_objects(b))
        assert "Open Grafana panel" in text
        assert "(PNG)" in text
        source = cast("dict[str, object]", captured[0]["source"])
        assert str(source["from_ms"]) in text
        assert str(source["to_ms"]) in text

    def test_failed_render_keeps_a_panel_link_and_visible_failure(self) -> None:
        """A failed render leaves a panel link and a visible failure."""
        self.client.render.side_effect = GraphError("RENDER_TIMEOUT")
        captured, missing = graphs.collect(self.event, self.client)
        assert not captured
        b = graphs.attach(prepare_bundle(self.event, {}, []), captured, missing)
        text = storage_markdown(storage_objects(b))
        assert "capture unavailable" in text
        assert "RENDER_TIMEOUT" in text
        assert "/d/" in text


class SnapshotTests(unittest.TestCase):
    """Tests for the telemetry snapshot receipt contract."""

    def collect(
        self, labels: dict[str, object] | None = None, *, fail: bool = False
    ) -> tuple[dict[str, object], Mock]:
        """Collect one telemetry snapshot, optionally failing the upstream read."""
        e = event(start="2026-11-11T09:00:00Z")
        e["labels"] = labels or {
            "alertname": "Test",
            "namespace": "api",
            "pod": "api-123",
            "container": "api",
        }
        h = Mock()
        if fail:
            h.request.side_effect = Failure("UPSTREAM_TIMEOUT")
        else:
            h.request.return_value = {
                "status": "success",
                "data": {"resultType": "streams", "result": []},
            }
        with patch("telemetry.time.time", return_value=1794388200):
            result = TelemetryCollector(h, "http://grafana.internal", "test-only").collect(e, {})
        return result, h

    def test_baseline_snapshot_exists_without_error_anchor_or_matching_lines(self) -> None:
        """The baseline snapshot exists without an error anchor or matching lines."""
        r, h = self.collect()
        artifacts = cast("list[dict[str, object]]", r["artifacts"])
        rows = [a for a in artifacts if "baseline-logs" in cast("str", a["name"])]
        assert len(rows) == 1
        c = cast("dict[str, object]", rows[0]["content"])
        response = cast("dict[str, object]", c["response"])
        assert response["status"] == "success"
        assert c["stored_lines"] == 0
        assert "error|exception" not in cast("str", c["query"])
        assert h.request.call_count <= MAX_TELEMETRY_REQUESTS

    def test_failed_read_is_a_receipt_not_an_empty_successful_snapshot(self) -> None:
        """A failed read yields a receipt, not an empty successful snapshot."""
        r, _h = self.collect(fail=True)
        artifacts = cast("list[dict[str, object]]", r["artifacts"])
        rows = [a for a in artifacts if "receipt" in cast("str", a["name"])]
        assert rows
        content = cast("dict[str, object]", rows[0]["content"])
        assert content["status"] == "failed"
        assert "response" not in content

    def test_unverified_scrape_exporter_is_not_used_as_affected_pod(self) -> None:
        """Unverified scrape exporters are never treated as the affected pod."""
        r, h = self.collect(
            {
                "alertname": "Test",
                "namespace": "cattle-system",
                "pod": "kube-state-metrics-abcd",
                "container": "kube-state-metrics",
            }
        )
        missing = cast("list[dict[str, object]]", r["missing"])
        assert any(x["reason"] == "EXPORTER_POD_NOT_VERIFIED" for x in missing)
        assert not any("/loki/" in c.args[1] for c in h.request.call_args_list)

    def test_invalid_pod_does_not_widen_to_namespace_only(self) -> None:
        """Invalid pod labels never widen the query to the whole namespace."""
        r, h = self.collect(
            {"alertname": "Test", "namespace": "api", "pod": "invalid pod!", "container": "api"}
        )
        missing = cast("list[dict[str, object]]", r["missing"])
        assert any(x["reason"] == "UNSAFE_LABEL" for x in missing)
        assert not any("/loki/" in c.args[1] for c in h.request.call_args_list)
