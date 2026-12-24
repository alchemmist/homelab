"""Contracts for SPI storage backend loading and serve wiring order."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
import pytest
import s3_evidence
import service
import storage_runtime as runtime


class Runtime(unittest.TestCase):
    """Check the file-based backend loading preconditions and serve wiring."""

    def test_off(self) -> None:
        """Without any backend selection the legacy backend is wired."""
        with patch.dict(os.environ, {}, clear=True):
            assert runtime.load_storage() == (None, "legacy")

    def test_private_checkpoint_selection(self) -> None:
        """No reuse of published credentials or accidental fallback to the PVC."""
        env = {
            "SPI_GRAPH_CHECKPOINT_BACKEND": "rustfs",
            "SPI_EVIDENCE_BACKEND": "s3",
            "SPI_POSTGRES_URL": "fixture",
            "SPI_S3_WRITER_FILE": "/s3-writer/credentials.json",
        }
        writer = ("a" * 32, "b" * 64)
        private = ("c" * 32, "d" * 64)
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(runtime, "_read_pair", return_value=writer),
            pytest.raises(RuntimeError, match="GRAPH_CHECKPOINT_CONFIGURATION_INVALID"),
        ):
            runtime.load_storage()
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(runtime, "_read_pair", side_effect=[private, writer]) as read,
        ):
            assert runtime.checkpoint_store() is not None
            assert [call.args[0] for call in read.call_args_list] == [
                "/graph-checkpoints/credentials.json",
                "/s3-writer/credentials.json",
            ]
        with (
            patch.dict(os.environ, {"SPI_GRAPH_CHECKPOINT_BACKEND": "invalid"}, clear=True),
            pytest.raises(RuntimeError, match="GRAPH_CHECKPOINT_CONFIGURATION_INVALID"),
        ):
            runtime.load_storage()

    def test_projected_file_and_invalid_inputs(self) -> None:
        """Only the exact projected writer file loads; bad inputs refuse."""
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "real"
            link = Path(d) / "credentials.json"
            link.symlink_to(target)
            real_open = os.open

            def opened(path: "str | os.PathLike[str]", flags: int, *args: int) -> int:
                """Redirect the pinned writer path to the projected fixture file."""
                return real_open(
                    link if str(path) == "/s3-writer/credentials.json" else path, flags, *args
                )

            for backend in ("legacy", "s3"):
                with (
                    patch.dict(
                        os.environ,
                        {
                            "SPI_EVIDENCE_BACKEND": backend,
                            "SPI_S3_WRITER_FILE": "/s3-writer/credentials.json",
                        },
                        clear=True,
                    ),
                    patch.object(os, "open", side_effect=opened),
                ):
                    target.touch()
                    target.chmod(0o600)
                    target.write_text(json.dumps({"access": "writer", "secret": "private"}))
                    target.chmod(0o440)
                    client, flag = runtime.load_storage()
                    assert isinstance(client, s3_evidence.S3Evidence)
                    assert flag == backend
                    for content, mode in [
                        ("{}", 0o600),
                        ('{"access":"a","secret":"b","secret":"c"}', 0o600),
                        ("x" * 8193, 0o600),
                        ('{"access":"a","secret":"b"}', 0o644),
                    ]:
                        target.chmod(0o600)
                        target.write_text(content)
                        target.chmod(mode)
                        with pytest.raises(
                            RuntimeError, match=r"^S3_WRITER_CONFIGURATION_INVALID$"
                        ):
                            runtime.load_storage()

    def test_serve_wires_engine_before_dispatch(self) -> None:
        """Serve wires storage into the engine before any dispatch is built."""

        class StopError(Exception):
            """Signal that the dispatcher was reached."""

        storage = object()
        with (
            patch.object(service, "load_storage", return_value=(storage, "legacy")),
            patch.object(service, "Store"),
            patch.object(service, "HTTP"),
            patch.object(service, "GitHub"),
            patch.object(service, "Model"),
            patch.object(service, "Evidence"),
            patch.object(service, "Delivery"),
            patch.object(service, "log_event"),
            patch.object(service, "Engine") as engine,
            patch.object(service, "Dispatcher", side_effect=StopError),
            patch.dict(
                os.environ,
                {
                    "LITELLM_KEY": "fake",
                    "GRAFANA_TOKEN": "fake",
                    "GRAFANA_URL": "fake",
                    "WORKER_TOKEN": "fake",
                },
            ),
        ):
            with pytest.raises(StopError):
                service.serve()
            assert engine.call_args.kwargs["storage"] is storage
            assert engine.call_args.kwargs["storage_backend"] == "legacy"
        with (
            patch.dict(os.environ, {"SPI_EVIDENCE_BACKEND": "s3"}, clear=True),
            patch.object(service, "Dispatcher") as dispatch,
            patch.object(service, "Store") as store,
        ):
            with pytest.raises(RuntimeError, match=r"S3_WRITER_CONFIGURATION_INVALID"):
                service.serve()
            dispatch.assert_not_called()
            store.assert_not_called()
