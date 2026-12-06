# Not scheduled: Nested suite omitted by the previous root-only inventory; dependency and execution safety review required before scheduling.
"""Tests for the SPI triage storage runtime."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "charts/spi-triage/files"))
import pytest
import service
import storage_runtime as runtime


class Runtime(unittest.TestCase):
    """Tests for the storage runtime configuration."""

    def test_off(self) -> None:
        """Verify the default runtime is off."""
        with patch.dict(os.environ, {}, clear=True):
            assert runtime.load_storage() == (None, "legacy")

    def test_projected_file_and_invalid_inputs(self) -> None:
        """Verify projected files and invalid input handling."""
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "real"
            link = Path(d) / "credentials.json"
            link.symlink_to(target)
            real_open = os.open

            def opened(path, flags, *args) -> int:
                return real_open(
                    link if str(path) == "/s3-writer/credentials.json" else path,
                    flags,
                    *args,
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
                    patch.object(runtime.os, "open", side_effect=opened),
                ):
                    target.touch()
                    target.chmod(0o600)
                    target.write_text(json.dumps({"access": "writer", "secret": "private"}))
                    target.chmod(0o440)
                    client, flag = runtime.load_storage()
                    assert isinstance(client, runtime.S3Evidence)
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
                        with pytest.raises(RuntimeError, match="^S3_WRITER_CONFIGURATION_INVALID$"):
                            runtime.load_storage()

    def test_serve_wires_engine_before_dispatch(self) -> None:
        """Verify serve wires the engine before dispatching."""

        class Stop(Exception):
            pass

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
            patch.object(service, "Dispatcher", side_effect=Stop),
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
            with pytest.raises(Stop):
                service.serve()
            assert engine.call_args.kwargs["storage"] is storage
            assert engine.call_args.kwargs["storage_backend"] == "legacy"
        with (
            patch.dict(os.environ, {"SPI_EVIDENCE_BACKEND": "s3"}, clear=True),
            patch.object(service, "Dispatcher") as dispatch,
            patch.object(service, "Store") as store,
        ):
            with pytest.raises(RuntimeError, match="S3_WRITER_CONFIGURATION_INVALID"):
                service.serve()
            dispatch.assert_not_called()
            store.assert_not_called()
