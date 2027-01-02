"""Pin the evidence bundle, telemetry and provenance contracts end to end.

These tests cover the paths a triage report depends on staying honest: redaction
that cannot leak or be talked into leaking, artifact publishing that reconciles
instead of duplicating when a response is lost, telemetry and provenance that
report "unknown" rather than inventing a value, and downloads that never trust a
stored checksum over the bytes they just read. Constants
pinned by these contract tests live right after the imports.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import sys
import tempfile
import time
import unittest
from copy import deepcopy
from pathlib import Path
from typing import Protocol, TypedDict, cast
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
import pytest
from core import REPORT_SCHEMA, Failure, Store, digest
from evidence_bundle import (
    PART_SIZE,
    index_markdown,
    index_marker,
    prepare_bundle,
    publish_parts,
    redact,
    trusted_comment,
)
from grafana_links import repair_markdown_links, require_explore_login
from integrations import GitHub, Model
from provenance import DeploymentCollector
from service import Engine
from telemetry import (
    MAX_REQUESTS,
    MAX_WINDOW_SECONDS,
    TelemetryCollector,
    _project_trace,
    absolute_window,
    grafana_explore_url,
)
from test_triage import event, report

GITHUB_BODY_LIMIT = 65536
PROVENANCE_READ_STEPS = 3
OWNER_CHAIN_LENGTH = 2
PRIMARY_MARKER_NUMBER = 9
MODEL_COMPLETION_CALLS = 2
SQLITE_TEMP_STORE_MEMORY = 2
SOURCE_FRAGMENT_REQUESTS = 1


class BundleArtifact(TypedDict):
    """Manifest entry describing one bundled artifact."""

    sha256: str
    truncated: bool


class BundleManifest(TypedDict):
    """Manifest listing the artifacts and links of a bundle."""

    artifacts: list[BundleArtifact]
    links: list[dict[str, str]]


class BundlePart(TypedDict):
    """Source excerpt staged into the diagnostic bundle."""

    id: str
    text: str
    marker: str


class Bundle(TypedDict):
    """Diagnostic bundle: manifest plus excerpt parts."""

    manifest: BundleManifest
    parts: list[BundlePart]


class TelemetryArtifact(TypedDict):
    """Telemetry record for one collected artifact."""

    name: str


class TelemetryGap(TypedDict):
    """Reason a telemetry artifact could not be collected."""

    reason: str


class TelemetryResult(TypedDict):
    """Telemetry collection result with artifacts, links and gaps."""

    artifacts: list[TelemetryArtifact]
    links: list[dict[str, object]]
    missing: list[TelemetryGap]


class ProvenanceResult(TypedDict):
    """Provenance collection result with artifacts and gaps."""

    artifacts: list[dict[str, object]]
    missing: list[dict[str, str]]


class ReconcileGateway(Protocol):
    """Duck-type of integrations.GitHub with an injectable comments double."""

    comments: Mock

    def reconcile(self, marker: str, number: int = 0) -> int:
        """Find the numbered issue's marker comment among trusted authors."""
        ...


class ArtifactTests(unittest.TestCase):
    """Bundle assembly, redaction, and the idempotency of comment publishing.

    The GitHub client is mocked throughout, so every assertion here is about the
    bundle the builder produces and the requests it chooses to make, not about
    network behaviour.
    """

    def bundle(self, text: str = "diagnostic") -> Bundle:
        """Build a one-artifact bundle around the shared sample failure event."""
        return cast(
            "Bundle",
            prepare_bundle(
                event(),
                {"window": {"start": 1, "end": 2}},
                [{"name": "logs.json", "content": text, "source": {"query": "test"}}],
            ),
        )

    def test_recursive_redaction_keeps_topology(self) -> None:
        """Redact nested secrets and credentials while keeping topology readable."""
        raw = {
            "password": "very confidential",
            "token": "abcdef",
            "stack": (
                'host=10.250.0.1 api_key="two words"\nCookie: foo=bar; session=abc\n'
                "Authorization: Bearer abcdef\npostgres://user:pass@db/foo"
            ),
            "pem": "-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----",
            "safe": "socrat-1",
        }
        value = json.dumps(redact(raw))
        assert "two words" not in value
        assert "foo=bar" not in value
        assert "user:pass" not in value
        assert "very confidential" not in value
        assert "10.250.0.1" in value
        assert "socrat-1" in value
        assert "BEGIN RSA" not in value

    def test_known_exact_secret(self) -> None:
        """Replace an explicitly supplied secret value verbatim."""
        assert redact("a super-secret-value b", ["super-secret-value"]) == "a [REDACTED] b"

    def test_deterministic_and_manifest(self) -> None:
        """Produce byte-identical bundles and record a digest per artifact."""
        a = self.bundle()
        assert a == self.bundle()
        assert "sha256" in a["manifest"]["artifacts"][0]
        assert a["parts"][0]["id"] == "MANIFEST"

    def test_explicit_truncation_and_parts(self) -> None:
        """Mark oversized content truncated and keep every part under the size cap."""
        b = self.bundle("x" * 100000)
        assert b["manifest"]["artifacts"][0]["truncated"]
        assert all(len(x["text"]) <= PART_SIZE for x in b["parts"])

    def test_no_arbitrary_links(self) -> None:
        """Drop a link injected into the manifest instead of rendering it."""
        b = self.bundle()
        b["manifest"]["links"] = [{"title": "evil", "url": "https://evil.example"}]
        assert "evil" not in index_markdown(b)

    def test_idempotent_parts(self) -> None:
        """Publish nothing twice when the recorded state already covers the parts."""
        g = Mock()
        g.comments.return_value = []
        g.request.return_value = {"html_url": "https://github.com/a/b/issues/1#issuecomment-1"}
        b = self.bundle()
        state: dict[str, object] = {}
        save = Mock()
        publish_parts(g, 9, b, state, save)
        n = g.request.call_count
        publish_parts(g, 9, b, state, save)
        assert g.request.call_count == n

    def test_lost_response_reconciles(self) -> None:
        """Recover a part whose response was lost by finding its marker in comments.

        The pending marker is persisted before the write, so a later pass can
        match the comment that GitHub did create and finish without posting a
        second copy.
        """
        g = Mock()
        g.comments.return_value = []
        g.request.side_effect = Failure("UPSTREAM_TIMEOUT")
        b = self.bundle()
        state: dict[str, object] = {}
        save = Mock()
        with pytest.raises(Failure):
            publish_parts(g, 9, b, state, save)
        marker = state["pending"]
        g.comments.return_value = [
            {
                "body": marker,
                "user": {"login": "renamed-socrat[bot]", "type": "Bot"},
                "performed_via_github_app": {"id": 5569869},
                "html_url": "https://github.com/test",
            }
        ]
        g.request.side_effect = None
        g.request.return_value = {"html_url": "https://github.com/test"}
        publish_parts(g, 9, b, state, save)
        assert state["index_done"]
        assert g.request.call_count == len(b["parts"]) + 1

    def test_ambiguous_not_blindly_retried(self) -> None:
        """Refuse to repeat a write that may already have landed server-side."""
        g = Mock()
        g.comments.return_value = []
        g.request.side_effect = Failure("HTTP_500")
        b = self.bundle()
        state: dict[str, object] = {}
        save = Mock()
        with pytest.raises(Failure):
            publish_parts(g, 9, b, state, save)
        with pytest.raises(Failure, match="WRITE_NEEDS_REVIEW"):
            publish_parts(g, 9, b, state, save)
        assert g.request.call_count == 1

    def test_index_ambiguous_reconciles(self) -> None:
        """Treat an already-posted index comment as success instead of rewriting it."""
        b = self.bundle()
        state = {"done": {p["marker"]: "url" for p in b["parts"]}, "index_pending": True}
        g = Mock()
        g.comments.return_value = [
            {
                "user": {"login": "renamed-socrat[bot]", "type": "Bot"},
                "performed_via_github_app": {"id": 5569869},
                "body": index_marker(b),
            }
        ]
        publish_parts(g, 9, b, state, Mock())
        g.request.assert_not_called()

    def test_rate_limit_is_retryable_without_ambiguous_intent(self) -> None:
        """Record no pending write for a 429, which cannot have created anything."""
        g = Mock()
        g.comments.return_value = []
        g.request.side_effect = Failure("HTTP_429")
        progress: dict[str, object] = {}
        with pytest.raises(Failure):
            publish_parts(g, 9, self.bundle(), progress, Mock())
        assert "pending" not in progress

    def test_untrusted_marker_cannot_hide_missing_artifact(self) -> None:
        """Ignore a marker posted by an unverified author and publish the part."""
        b = self.bundle()
        g = Mock()
        g.comments.return_value = [{"body": b["parts"][0]["marker"], "user": {"login": "unknown"}}]
        g.request.return_value = {}
        publish_parts(g, 9, b, {}, Mock())
        assert g.request.call_count == len(b["parts"]) + 1

    def test_fence_injection_remains_data(self) -> None:
        """Keep injected code fences inert inside a part body."""
        b = self.bundle("```\nmalicious\n````")
        g = Mock()
        g.comments.return_value = []
        g.request.return_value = {}
        publish_parts(g, 9, b, {}, Mock())
        assert "````text" in g.request.call_args_list[1].args[2]["body"]
        assert "\\u0060" in g.request.call_args_list[1].args[2]["body"]


class TelemetryTests(unittest.TestCase):
    """Log/trace discovery, request bounding, and link construction.

    A scripted HTTP double answers by URL path, so a test can assert both what
    the collector found and how many requests it needed to find it.
    """

    def response(
        self,
        _unused_method: str,
        url: str,
        *_unused_args: object,
        **_unused_kw: object,
    ) -> dict[str, object]:
        """Answer a Grafana-shaped request from a fixed Tempo, Loki and trace script."""
        if "/api/search?" in url:
            return {"traces": [{"traceID": "a" * 32}]}
        if "/api/traces/" in url:
            return {
                "resourceSpans": [
                    {
                        "scopeSpans": [
                            {
                                "spans": [
                                    {
                                        "traceId": "a" * 32,
                                        "spanId": "b" * 16,
                                        "name": "request",
                                        "status": {"code": 2},
                                    }
                                ]
                            }
                        ]
                    }
                ]
            }
        if "/query_range?" in url:
            return {
                "status": "success",
                "data": {
                    "resultType": "streams",
                    "result": [
                        {
                            "stream": {"pod": "test"},
                            "values": [["1793710800000000000", "error trace_id=" + "a" * 32]],
                        }
                    ],
                },
            }
        return {"data": {"result": []}}

    def collect(self, labels: dict[str, str] | None = None) -> tuple[Mock, TelemetryResult]:
        """Run the collector against the scripted double with a pinned clock."""
        h = Mock()
        h.request.side_effect = self.response
        e = event()
        cast("dict[str, object]", e["labels"]).update(labels or {})
        with patch("telemetry.time.time", return_value=1793711400):
            r = TelemetryCollector(h, "http://grafana", "fake").collect(e, {})
        return h, cast("TelemetryResult", r)

    def test_log_trace_discovery_and_bounds(self) -> None:
        """Find a trace through logs, link it, and stay inside the request cap."""
        h, r = self.collect({"pod": "test-pod", "service": "test"})
        assert any("tempo-trace" in a["name"] for a in r["artifacts"])
        assert h.request.call_count <= MAX_REQUESTS
        assert r["links"]

    def test_unsafe_pod_does_not_widen(self) -> None:
        """Reject a label that could escape its matcher instead of querying with it."""
        h, r = self.collect({"pod": 'bad"} |= "secret'})
        assert not any("/query_range?" in x.args[1] for x in h.request.call_args_list)
        assert any(x["reason"] == "UNSAFE_LABEL" for x in r["missing"])

    def test_links_absolute_decodable(self) -> None:
        """Encode an Explore link whose pane survives a decode round trip intact."""
        url = grafana_explore_url(
            "https://grafana.socrat.alchemmist.xyz", "prometheus", 'up{job="x"}', 10, 20, "expr"
        )
        q = parse_qs(urlsplit(url).query)
        pane = json.loads(q["panes"][0])["spi"]
        assert pane["range"] == {"from": "10000", "to": "20000"}
        assert pane["queries"][0]["expr"] == 'up{job="x"}'

    def test_window_capping(self) -> None:
        """Cap an open-ended window and say that the cap was applied."""
        w = absolute_window("2026-11-03T00:00:00Z", None, 1793711400)
        assert cast("int", w["end"]) - cast("int", w["start"]) <= MAX_WINDOW_SECONDS
        assert w["span_capped"]

    def test_failed_source_not_empty_success(self) -> None:
        """Report a refused source as missing rather than as an empty result."""
        h = Mock()
        h.request.side_effect = Failure("HTTP_403")
        with patch("telemetry.time.time", return_value=1793711400):
            r = TelemetryCollector(h, "http://grafana", "fake").collect(event(), {})
        assert any(x["reason"] == "HTTP_403" for x in cast("TelemetryResult", r)["missing"])

    def test_trace_exception_events_and_resource_version(self) -> None:
        """Project a trace's exception text and version while dropping secret attributes."""
        raw = {
            "resourceSpans": [
                {
                    "resource": {
                        "attributes": [{"key": "service.version", "value": {"stringValue": "v1.2"}}]
                    },
                    "scopeSpans": [
                        {
                            "spans": [
                                {
                                    "traceId": "a" * 32,
                                    "events": [
                                        {
                                            "name": "exception",
                                            "attributes": [
                                                {
                                                    "key": "exception.stacktrace",
                                                    "value": {
                                                        "stringValue": "Traceback: real error"
                                                    },
                                                },
                                                {
                                                    "key": "password",
                                                    "value": {"stringValue": "hidden"},
                                                },
                                            ],
                                        }
                                    ],
                                }
                            ]
                        }
                    ],
                }
            ]
        }
        value = _project_trace(raw, "a" * 32)
        assert value is not None
        spans = cast("list[dict[str, object]]", value["spans"])
        context = cast("dict[str, object]", spans[0]["resource_context"])
        assert context["service.version"] == "v1.2"
        assert "Traceback: real error" in json.dumps(value)
        assert "hidden" not in json.dumps(value)

    def test_no_data_explicit(self) -> None:
        """Say no lines matched when the query succeeded but returned nothing."""
        h = Mock()
        h.request.return_value = {
            "status": "success",
            "data": {"resultType": "streams", "result": []},
        }
        with patch("telemetry.time.time", return_value=1793711400):
            r = TelemetryCollector(h, "http://grafana", "fake").collect(event(), {})
        assert any(
            x["reason"] == "NO_MATCHING_LINES" for x in cast("TelemetryResult", r)["missing"]
        )


class ProvenanceTests(unittest.TestCase):
    """Cover deployed-workload provenance and the gitops source binding."""

    def test_project_does_not_export_env_or_secret(self) -> None:
        """Drop env values and secret text while keeping the image digest."""
        obj = {
            "kind": "Pod",
            "metadata": {"name": "test", "annotations": {"secret": "hidden"}},
            "spec": {
                "containers": [
                    {
                        "name": "app",
                        "image": "image:tag",
                        "env": [{"name": "PASSWORD", "value": "hidden"}],
                    }
                ]
            },
            "status": {
                "containerStatuses": [
                    {
                        "name": "app",
                        "imageID": "containerd://sha256:" + "a" * 64,
                        "state": {"terminated": {"exitCode": 1, "message": "hidden"}},
                    }
                ]
            },
        }
        data = DeploymentCollector.project(obj)
        assert "hidden" not in json.dumps(data)
        assert "imageID" in json.dumps(data)

    def test_owner_chain_and_digest(self) -> None:
        """Walk pod to ReplicaSet to Deployment and record the owner chain."""
        reader = Mock()
        reader.side_effect = [
            {
                "kind": "Pod",
                "metadata": {
                    "name": "pod",
                    "ownerReferences": [{"kind": "ReplicaSet", "name": "rs"}],
                },
                "status": {"containerStatuses": [{"name": "app", "imageID": "digest"}]},
                "spec": {"containers": [{"name": "app", "image": "img"}]},
            },
            {
                "kind": "ReplicaSet",
                "metadata": {
                    "name": "rs",
                    "ownerReferences": [{"kind": "Deployment", "name": "dep"}],
                },
            },
            {
                "kind": "Deployment",
                "metadata": {
                    "name": "dep",
                    "annotations": {"deployment.kubernetes.io/revision": "3"},
                },
            },
        ]
        e = event()
        cast("dict[str, object]", e["labels"])["pod"] = "pod"
        r = cast("ProvenanceResult", DeploymentCollector(reader=reader).collect(e))
        assert reader.call_count == PROVENANCE_READ_STEPS
        first = r["artifacts"][0]
        content = cast("dict[str, object]", first["content"])
        workloads = cast("list[dict[str, object]]", content["workloads"])
        owner_chain = cast("list[object]", workloads[0]["owner_chain"])
        assert len(owner_chain) == OWNER_CHAIN_LENGTH

    def test_invalid_scope_no_read(self) -> None:
        """Refuse any Kubernetes read for a namespace that is not a safe token."""
        reader = Mock()
        e = event()
        cast("dict[str, object]", e["labels"])["namespace"] = "../secrets"
        r = cast("ProvenanceResult", DeploymentCollector(reader=reader).collect(e))
        reader.assert_not_called()
        assert r["missing"][0]["reason"] == "INVALID_WORKLOAD_SCOPE"

    def test_systemd_not_exporter_pod(self) -> None:
        """Skip provenance collection for a systemd unit rather than a pod."""
        reader = Mock()
        e = event()
        cast("dict[str, object]", e["labels"])["name"] = "otel.service"
        DeploymentCollector(reader=reader).collect(e)
        reader.assert_not_called()

    def test_immutable_gitops_digest_mapping(self) -> None:
        """Resolve a running digest to its declared source revision in GitOps."""
        digest = "sha256:" + "b" * 64
        revision = "c" * 40
        ref = "d" * 40
        text = (
            "image:\n  repository: harbor.socrat.alchemmist.xyz/homelab/socrat-bot\n  tag: "
            + revision
            + "\n  digest: "
            + digest
            + "\n"
        )
        g = Mock()
        g.request.side_effect = [
            [{"sha": ref}],
            {
                "encoding": "base64",
                "size": len(text),
                "content": base64.b64encode(text.encode()).decode(),
            },
        ]
        h = Mock()
        h.request.return_value = {"sha": revision}
        workload: dict[str, object] = {
            "image": "harbor.socrat.alchemmist.xyz/homelab/socrat-bot@" + digest,
            "imageID": "child-digest",
        }
        r = DeploymentCollector(h, g).gitops_source("homelab/socrat-bot", workload)
        assert r is not None
        content = cast("dict[str, object]", r["content"])
        assert content["declared_source_revision"] == revision
        assert not content["source_equivalence_proven"]
        assert ref in cast("str", content["release_manifest_url"])

    def test_different_digest_cannot_claim_main_is_deployed(self) -> None:
        """Return no source claim when the deployed digest is absent from GitOps."""
        text = (
            "image:\n  repository: harbor.socrat.alchemmist.xyz/homelab/socrat-bot\n  tag: "
            + "c" * 40
            + "\n  digest: sha256:"
            + "d" * 64
            + "\n"
        )
        g = Mock()
        g.request.side_effect = [
            [{"sha": "e" * 40}],
            {
                "encoding": "base64",
                "size": len(text),
                "content": base64.b64encode(text.encode()).decode(),
            },
        ]
        h = Mock()
        workload: dict[str, object] = {
            "image": "harbor.socrat.alchemmist.xyz/homelab/socrat-bot@sha256:" + "b" * 64
        }
        r = DeploymentCollector(h, g).gitops_source("homelab/socrat-bot", workload)
        assert r is None
        h.request.assert_not_called()

    def test_source_excerpt_is_pinned_and_traversal_rejected(self) -> None:
        """Fetch source fragments at the pinned ref and reject path traversal."""
        ref = "c" * 40
        h = Mock()
        h.request.return_value = {
            "encoding": "base64",
            "size": 20,
            "content": base64.b64encode(b"line one\nline two").decode(),
            "sha": "blob",
        }
        proof: dict[str, object] = {
            "artifacts": [
                {
                    "name": "deployed-source-gitops.json",
                    "content": {
                        "declared_source_revision": ref,
                        "source_commit_url": "https://github.com/alchemmist/homelab/tree/" + ref,
                    },
                }
            ]
        }
        telemetry: dict[str, object] = {
            "artifacts": [
                {"content": "File /app/socrat_bot/main.py, line 2; socrat_bot/../secret.py"}
            ]
        }
        r = DeploymentCollector(h).source_fragments(proof, telemetry)
        assert h.request.call_count == SOURCE_FRAGMENT_REQUESTS
        assert "/homelab/contents/services/socrat-bot/src/socrat_bot/main.py?" in h.request.call_args.args[1]
        assert "?ref=" + ref in cast("str", h.request.call_args.args[1])
        artifacts = cast("list[dict[str, object]]", r["artifacts"])
        excerpt = cast("dict[str, object]", artifacts[0]["content"])
        assert "line two" in cast("str", excerpt["excerpt"])

    def test_absent_identity_explicit(self) -> None:
        """Report a missing Kubernetes read identity rather than reading blindly."""
        e = event()
        cast("dict[str, object]", e["labels"])["pod"] = "app"
        with patch("provenance.ROOT", Path("/nonexistent")):
            r = cast("ProvenanceResult", DeploymentCollector().collect(e))
        assert r["missing"][0]["reason"] == "KUBERNETES_READ_IDENTITY_MISSING"


class EngineArtifactTests(unittest.TestCase):
    """Cover artifact publication recovery across a stage timeout."""

    def test_primary_is_not_repeated_after_artifact_timeout(self) -> None:
        """Resume publication after a timeout without recreating the primary issue."""
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "db")
            g = Mock()
            g.snapshot.return_value = []
            g.open_signature.return_value = digest([])
            g.comments.return_value = []
            g.request.side_effect = [{"number": 9}, Failure("UPSTREAM_TIMEOUT")]
            model = Mock()
            model.match.return_value = {"candidates": []}
            model.analyze.return_value = report()
            evidence = Mock()
            e = event()
            bundle = prepare_bundle(
                e, {}, [{"name": "test.json", "content": {"observation": "real fixture"}}]
            )
            evidence.collect.return_value = {"bundle": bundle}
            engine = Engine(store, g, model, evidence, write=True)
            store.enqueue(e)
            key = cast("str", store.claim()["job_id"])
            for stage in ("match", "collect", "analyze"):
                engine.run(stage, key)
            with pytest.raises(Failure):
                engine.run("publish", key)
            saved = store.get(key)
            result = cast("dict[str, object]", saved["result"])
            marker = cast("dict[str, object]", result["artifact_publication"])["pending"]
            intent = json.loads(cast("str", saved["intent"]))
            assert cast("dict[str, object]", intent)["primary_done"]
            g.comments.return_value = [
                {
                    "body": marker,
                    "user": {"login": "renamed-socrat[bot]", "type": "Bot"},
                    "performed_via_github_app": {"id": 5569869},
                    "html_url": "https://github.com/comment",
                }
            ]
            g.request.side_effect = None
            g.request.return_value = {"html_url": "https://github.com/comment"}
            with store.db() as c:
                c.execute("UPDATE jobs SET available=0,lease=0")
            store.claim()
            engine.run("publish", key)
            assert store.get(key)["state"] == "complete"
            g.reconcile.assert_not_called()
            assert sum(x.args[1] == "/issues" for x in g.request.call_args_list) == 1


class DownloadTests(unittest.TestCase):
    """Cover the comment-part download format and its checksums."""

    def test_roundtrip_and_checksum(self) -> None:
        """Reconstruct a bundle from comment parts and reject a tampered body."""
        path = Path(__file__).resolve().parents[2] / "integrations/evidence/download.py"
        spec = importlib.util.spec_from_file_location("spi_download", path)
        assert spec is not None
        assert spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        e = event()
        bundle = prepare_bundle(
            e, {}, [{"name": "logs.json", "content": "line one\nline two ` data"}]
        )
        g = Mock()
        g.comments.return_value = []
        g.request.return_value = {"html_url": "https://github.com/comment"}
        publish_parts(g, 9, bundle, {}, Mock())
        comments = [
            {
                "body": x.args[2]["body"],
                "user": {"login": "renamed-socrat[bot]", "type": "Bot"},
                "performed_via_github_app": {"id": 5569869},
            }
            for x in g.request.call_args_list
        ]
        files = module.reconstruct(comments, e["event_key"])
        assert json.loads(files["E001-logs.json"]) == "line one\nline two ` data"
        manifest = {
            "event_key": e["event_key"],
            "artifacts": [
                {"id": "E001", "name": "empty", "stored_chars": 0, "sha256": "incorrect"}
            ],
        }
        empty_files = {"MANIFEST-event.json": json.dumps(manifest).encode()}
        module._verify_manifest(empty_files, e["event_key"])
        with pytest.raises(ValueError, match="MANIFEST_CHECKSUM_MISMATCH"):
            module._verify_manifest({**empty_files, "E001-empty": b""}, e["event_key"])
        other = {"MANIFEST-other.json": b'{"event_key":"unrelated"}'}
        module._verify_manifest({**other, **files}, e["event_key"])
        module._verify_manifest({**files, **other}, e["event_key"])
        with pytest.raises(ValueError, match="MISSING_OR_WRONG_MANIFEST"):
            module._verify_manifest({**empty_files, **files}, e["event_key"])
        tampered = cast("str", comments[1]["body"]).replace("line one", "tampered")
        comments[1]["body"] = tampered
        with pytest.raises(ValueError, match="CHECKSUM"):
            module.reconstruct(comments, e["event_key"])

    def test_primary_and_all_parts_have_bounded_bodies(self) -> None:
        """Keep every published comment body under the GitHub size limit."""
        bundle = prepare_bundle(event(), {}, [{"name": "test.json", "content": "`" * 100000}])
        g = Mock()
        g.comments.return_value = []
        g.request.return_value = {}
        publish_parts(g, 9, bundle, {}, Mock())
        assert all(len(x.args[2]["body"]) < GITHUB_BODY_LIMIT for x in g.request.call_args_list)


class ModelEvidenceTests(unittest.TestCase):
    """Cover model enforcement of valid evidence citations."""

    def test_facts_require_valid_existing_evidence_ids(self) -> None:
        """Reject a model report that cites an evidence id not in the index."""
        bad = report()
        bad["facts"] = ["A guessed fact [E999]"]
        good = report()
        good["facts"] = ["An alert fired [E001]."]
        h = Mock()
        h.request.side_effect = [
            {"choices": [{"message": {"content": json.dumps(bad)}}]},
            {"choices": [{"message": {"content": json.dumps(good)}}]},
        ]
        result = Model(h, "fake", min_interval=0, store=Mock()).call(
            "analyze",
            {"evidence": {"artifact_context": {"index": [{"id": "E001"}]}}},
            REPORT_SCHEMA,
            time.monotonic() + 20,
        )
        assert result == good
        assert h.request.call_count == MODEL_COMPLETION_CALLS


class PrimaryReconciliationTests(unittest.TestCase):
    """Cover trusted-author reconciliation of the primary marker."""

    def test_issue_without_app_metadata_uses_immutable_bot_id(self) -> None:
        """Trust a bot comment by immutable id when app metadata is absent."""
        assert trusted_comment({"user": {"id": 351189559, "type": "Bot", "login": "renamed"}})
        assert not trusted_comment({"user": {"id": 123, "type": "Bot", "login": "socrat-bot[bot]"}})

    def test_primary_marker_requires_actual_app_author(self) -> None:
        """Reconcile the marker only when the comment came from the GitHub app."""
        g = cast("ReconcileGateway", GitHub(Mock(), "/unused"))
        g.comments = Mock(return_value=[{"body": "marker", "user": {"type": "User"}}])
        assert g.reconcile("marker", PRIMARY_MARKER_NUMBER) == 0
        g.comments.return_value = [
            {"body": "marker", "user": {"type": "Bot"}, "performed_via_github_app": {"id": 5569869}}
        ]
        assert g.reconcile("marker", PRIMARY_MARKER_NUMBER) == PRIMARY_MARKER_NUMBER


class SQLiteTempStoreTests(unittest.TestCase):
    """Cover the SQLite job store using an in-memory temp store."""

    def test_all_connections_use_memory_temp_store(self) -> None:
        """Run the SQLite store on an in-memory temp store and recover the job.

        A pragma temp_store value of 2 selects the in-memory
        SQLite temp backend.
        """
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d) / "db")
            postgres_url = cast("str | None", getattr(store, "pg_url", None))
            if not postgres_url:
                with store.db() as c:
                    assert c.execute("pragma temp_store").fetchone()[0] == SQLITE_TEMP_STORE_MEMORY
            store.enqueue(event())
            store.claim()
            assert store.recover_on_start() == 1
            counts = cast("dict[str, int]", store.health()["counts"])
            assert counts.get("retry") == 1


if __name__ == "__main__":
    unittest.main()


class GrafanaLoginLinkTests(unittest.TestCase):
    """Cover forcing native login on generated Grafana explore links."""

    def test_generator_requests_native_login_and_keeps_absolute_state(self) -> None:
        """Force native login and keep the absolute range in each explore link."""
        for uid, field, query in [
            ("prometheus", "expr", 'up{job="x"}'),
            ("loki", "expr", '{unit="a.service"} |= "error"'),
            ("tempo", "query", '{resource.service.name="socrat-bot"}'),
        ]:
            url = grafana_explore_url(
                "https://grafana.socrat.alchemmist.xyz", uid, query, 10, 20, field
            )
            params = parse_qs(urlsplit(url).query)
            assert params["forceLogin"] == ["true"]
            assert url.endswith("&forceLogin=true")
            pane = json.loads(params["panes"][0])["spi"]
            assert pane["queries"][0][field] == query
            assert pane["range"] == {"from": "10000", "to": "20000"}

    def test_cached_manifest_is_not_mutated(self) -> None:
        """Add the login flag without mutating the cached bundle manifest."""
        b = ArtifactTests().bundle()
        old = grafana_explore_url(
            "https://grafana.socrat.alchemmist.xyz", "tempo", "a" * 32, 10, 20, "query"
        ).replace("&forceLogin=true", "")
        b["manifest"]["links"] = [{"title": "Trace", "url": old}]
        snapshot = deepcopy(b)
        assert "forceLogin=true" in index_markdown(b)
        assert b == snapshot

    def test_repair_is_idempotent_and_does_not_touch_artifact_json(self) -> None:
        """Repair markdown links idempotently while leaving embedded JSON intact."""
        url = grafana_explore_url(
            "https://grafana.socrat.alchemmist.xyz", "loki", '{pod="test"}', 10, 20, "expr"
        ).replace("&forceLogin=true", "")
        body = "[Logs](" + url + ")\n```json\n" + json.dumps({"original_url": url}) + "\n```"
        repaired = repair_markdown_links(body)
        assert repaired == repair_markdown_links(repaired)
        assert json.dumps({"original_url": url}) in repaired
        assert "[Logs](" + url + "&forceLogin=true)" in repaired

    def test_external_origin_unchanged_and_duplicate_flags_removed(self) -> None:
        """Leave a look-alike external host alone and drop duplicate login flags."""
        evil = "https://grafana.socrat.alchemmist.xyz.evil.example/explore?forceLogin=false"
        assert require_explore_login(evil) == evil
        url = (
            "https://grafana.socrat.alchemmist.xyz/explore?orgId=1&forceLogin=false&forceLogin=true"
        )
        assert parse_qs(urlsplit(require_explore_login(url)).query)["forceLogin"] == ["true"]
