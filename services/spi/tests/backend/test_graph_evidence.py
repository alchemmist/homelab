"""Graph evidence snapshot contract tests over the mocked renderer client.

Both graphs of the mixed deadline fixture capture within the
widened window.
"""

import copy
import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from typing import Protocol, cast, override
from unittest.mock import Mock, patch

import graph_evidence as graphs
import pytest
from core import Failure
from evidence_bundle import prepare_bundle, publish_parts, storage_objects
from graph_checkpoints import GraphCheckpoints
from graph_contract import GraphError, validate_png
from s3_evidence import StorageTransient
from test_graph_contract import annotation, graph, png

GRAPH_CAPTURE_COUNT = 2


class GraphReader(Protocol):
    """Structural type of the external gateway evidence Reader."""

    def read(self, name: str) -> object:
        """Return the exact stored bytes for one object name."""
        ...


class GraphEvidenceTests(unittest.TestCase):
    """Snapshot, attach and integrity contracts for graph evidence."""

    @override
    def setUp(self) -> None:
        """Patch storage roots and fake the renderer client each time."""
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = patch.object(graphs, "ARTIFACT_ROOT", Path(self.tmp.name) / "graphs")
        root.start()
        self.addCleanup(root.stop)
        space = patch.object(graphs, "MIN_FREE_BYTES", 0)
        space.start()
        self.addCleanup(space.stop)
        self.event = {
            "event_key": "a" * 64,
            "episode": "b" * 64,
            "status": "firing",
            "startsAt": "2020-01-01T00:00:00Z",
            "endsAt": None,
            "labels": {"service": "api"},
            "annotations": {"spi_graphs": annotation()},
        }
        self.raw = png()
        self.client = Mock()
        self.client.render.return_value = (self.raw, validate_png(self.raw))

    def test_retry_reuses_snapshot_without_transport(self) -> None:
        """A retry reuses the durable snapshot without another transport call."""
        first, missing = graphs.collect(self.event, self.client)
        assert not missing
        second, missing = graphs.collect(self.event, self.client)
        assert not missing
        assert first == second
        assert self.client.render.call_count == 1
        assert graphs.read_artifact(first[0]["reference"]) == self.raw

    def test_private_remote_retry(self) -> None:
        """Rehydrate exactly the same references and bytes without opening a local spool."""
        objects: dict[str, bytes] = {}

        def wire(
            method: str, path: str, headers: dict[str, str], body: bytes, seconds: float
        ) -> tuple[int, dict[str, str], bytes]:
            """Emulate a private conditional store across worker replacements."""
            assert path.startswith("/spi-evidence/spi-checkpoints/v1/")
            assert seconds > 0
            if method == "GET":
                return (200, {}, objects[path]) if path in objects else (404, {}, b"")
            assert headers["If-None-Match"] == "*"
            assert path not in objects
            objects[path] = body
            return 200, {}, b""

        with patch.object(
            graphs,
            "checkpoint_store",
            side_effect=lambda: GraphCheckpoints("access", "secret", transport=wire),
        ):
            first, missing = graphs.collect(self.event, self.client)
            assert not missing
            assert graphs.collect(self.event, self.client) == (first, [])
            self.client.render.assert_called_once()
            assert graphs.read_artifact(first[0]["reference"]) == self.raw
            bundle = graphs.attach(
                prepare_bundle(self.event, {}, [{"name": "logs.json", "content": "original"}]),
                first,
                [],
            )
            assert storage_objects(bundle)[-1][1] == self.raw
            annotations = cast("dict[str,object]", self.event["annotations"])
            annotations["spi_graphs"] = annotation([graph(panel_id=13)])
            with pytest.raises(Failure, match="STORAGE_CONFLICT"):
                graphs.collect(self.event, self.client)
            objects.clear()
            with pytest.raises(Failure, match="STORAGE_INTEGRITY"):
                graphs.read_artifact(first[0]["reference"])
        assert not graphs.ARTIFACT_ROOT.exists()

    def test_remote_failure_is_not_a_cache_miss(self) -> None:
        """An unavailable backend must never render or fall back to PVC."""
        remote = Mock()
        remote.load.side_effect = StorageTransient()
        with (
            patch.object(graphs, "checkpoint_store", return_value=remote),
            pytest.raises(Failure, match="STORAGE_TRANSIENT"),
        ):
            graphs.collect(self.event, self.client)
        self.client.render.assert_not_called()
        assert not graphs.ARTIFACT_ROOT.exists()

    def test_model_context_and_binary_roundtrip(self) -> None:
        """Attachment upgrades the bundle and round-trips exact PNG bytes.

        The external Reader contract already supports v3 and
        must read exact bytes.
        """
        captured, missing = graphs.collect(self.event, self.client)
        bundle = prepare_bundle(self.event, {}, [{"name": "logs.json", "content": "original text"}])
        original_context = copy.deepcopy(bundle["model_context"])
        result = graphs.attach(bundle, captured, missing)
        assert result["model_context"] == original_context
        assert cast("dict[str, object]", bundle["manifest"])["format"] == "socrat-evidence-v2"
        assert cast("dict[str, object]", result["manifest"])["format"] == "socrat-evidence-v3"
        assert "data_base64" not in json.dumps(result)
        objects = storage_objects(result)
        assert objects[-1][1] == self.raw
        assert objects[-1][0].endswith(".png")
        manifest = json.loads(objects[0][1])
        assert manifest["artifacts"][-1]["sha256"] == hashlib.sha256(self.raw).hexdigest()
        gateway_path = Path(__file__).resolve().parents[2] / "integrations/evidence/gateway.py"
        spec = importlib.util.spec_from_file_location("graph_reader_contract", gateway_path)
        if spec is None or spec.loader is None:
            msg = "gateway reader contract is not importable"
            raise RuntimeError(msg)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        reader = cast("GraphReader", object.__new__(cast("type", module.Reader)))
        reader_getitem_slot = "object"
        object.__setattr__(reader, reader_getitem_slot, dict(objects).__getitem__)
        assert reader.read(objects[-1][0]) == self.raw
        assert reader.read(objects[1][0]) == objects[1][1]
        with pytest.raises(Failure, match="GRAPH_REQUIRES_S3"):
            publish_parts(Mock(), 1, result, {}, Mock())

    def test_capture_is_partial_and_honest(self) -> None:
        """Missing panels are reported honestly alongside the captured ones."""
        annotations = cast("dict[str, object]", self.event["annotations"])
        annotations["spi_graphs"] = annotation(
            [graph(), graph(id="missing", variables={"node": {"label": "node"}})]
        )
        captured, missing = graphs.collect(self.event, self.client)
        assert len(captured) == 1
        assert missing == [{"source": "graph:missing", "reason": "MISSING_LABEL"}]

    def test_spec_change_cannot_rewrite_immutable_capture(self) -> None:
        """A changed graph spec never rewrites an immutable capture."""
        graphs.collect(self.event, self.client)
        annotations = cast("dict[str, object]", self.event["annotations"])
        annotations["spi_graphs"] = annotation([graph(panel_id=13)])
        with pytest.raises(GraphError, match="GRAPH_CHECKPOINT_CONFLICT"):
            graphs.collect(self.event, self.client)

    def test_malformed_checkpoint_is_preserved_and_refused_without_render(self) -> None:
        """A missing key cannot escape the graph gap contract or cause another render."""
        graphs.collect(self.event, self.client)
        capture = next(graphs.ARTIFACT_ROOT.glob("*/capture.json"))
        original = json.loads(capture.read_text())
        for state, reason in (
            ({}, "GRAPH_CHECKPOINT_CONFLICT"),
            ([], "GRAPH_CHECKPOINT_CONFLICT"),
            ({"specs": original["specs"]}, "GRAPH_CHECKPOINT_INVALID"),
        ):
            raw = json.dumps(state)
            capture.write_text(raw)
            with self.subTest(state=state), pytest.raises(GraphError, match=reason):
                graphs.collect(self.event, self.client)
            assert capture.read_text() == raw
        self.client.render.assert_called_once()

    def test_non_object_annotations_are_invalid_not_absent(self) -> None:
        """Reject malformed annotations before I/O, but accept absent graph specs."""
        with pytest.raises(GraphError, match="INVALID_SPEC"):
            graphs.collect({**self.event, "annotations": []}, self.client)
        assert graphs.collect({**self.event, "annotations": {}}, self.client) == ([], [])
        self.client.render.assert_not_called()
        assert not graphs.ARTIFACT_ROOT.exists()

    def test_collection_budget_defers_without_losing_captured_png(self) -> None:
        """A deferred capture keeps its PNG and completes on a wider deadline."""
        annotations = cast("dict[str, object]", self.event["annotations"])
        annotations["spi_graphs"] = annotation([graph(), graph(id="context", panel_id=13)])
        now = [0]

        def render(*_args: object, **_kwargs: object) -> tuple[bytes, dict[str, object]]:
            """Advance the fake clock once per paid render call."""
            now[0] += 10
            return self.raw, validate_png(self.raw)

        self.client.render.side_effect = render
        with patch("graph_evidence.time.monotonic", side_effect=lambda: now[0]) as _clock:
            with pytest.raises(GraphError, match="GRAPH_CAPTURE_DEFERRED"):
                graphs.collect(self.event, self.client, deadline=10)
            captured, missing = graphs.collect(self.event, self.client, deadline=30)
        assert len(captured) == GRAPH_CAPTURE_COUNT
        assert not missing
        assert self.client.render.call_count == GRAPH_CAPTURE_COUNT

    def test_no_path_traversal_or_symlink(self) -> None:
        """Traversal references and symlinked artifacts are rejected."""
        for ref in (
            {"event_key": "../outside", "render_digest": "a" * 64},
            {"event_key": "a" * 64, "render_digest": "../outside"},
        ):
            with pytest.raises(GraphError):
                graphs.read_artifact(ref)
        captured, _ = graphs.collect(self.event, self.client)
        ref = cast("dict[str, str]", captured[0]["reference"])
        path = graphs.ARTIFACT_ROOT / ref["event_key"] / (ref["render_digest"] + ".png")
        path.unlink()
        path.symlink_to("/etc/passwd")
        with pytest.raises(OSError, match=r"[Errno 40]"):
            graphs.read_artifact(ref)

    def test_tamper_detected_before_s3(self) -> None:
        """A tampered PNG fails the integrity check before any upload."""
        captured, missing = graphs.collect(self.event, self.client)
        bundle = graphs.attach(prepare_bundle(self.event, {}, []), captured, missing)
        ref = cast("dict[str, str]", captured[0]["reference"])
        path = graphs.ARTIFACT_ROOT / ref["event_key"] / (ref["render_digest"] + ".png")
        path.write_bytes(b"not a png")
        with pytest.raises(Failure, match="STORAGE_INTEGRITY"):
            storage_objects(bundle)


if __name__ == "__main__":
    unittest.main()
