"""Offline operator migration gates against private synthetic trees."""

import hashlib
import json
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, override
from unittest.mock import patch

import pytest

if TYPE_CHECKING:
    from services.spi.backend import graph_migration as runner
    from services.spi.tests.backend.test_graph_checkpoints import CAPTURE, EVENT
else:
    import graph_migration as runner
    from test_graph_checkpoints import CAPTURE, EVENT


class Migration(unittest.TestCase):
    """Exercise the runner without a port-forward or cluster credentials."""

    @override
    def setUp(self) -> None:
        """Prepare private real directories and a journaled test identity."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        source = self.root / "graphs"
        source.mkdir(mode=0o700)
        (source / EVENT).mkdir(mode=0o700)
        self.write(source / EVENT / "capture.json", CAPTURE)
        self.backup = self.root / "backup"
        shutil.copytree(source, self.backup)
        self.request = runner.Request(
            source,
            self.root / "receipt",
            "12345678-1234-1234-1234-123456789abc",
            "a" * 40,
            "snapshot-001",
        )
        self.write(
            self.root / "checkpoint-credentials.json",
            json.dumps({"access": "a" * 32, "secret": "b" * 64}).encode(),
        )
        self.journal = self.root / "checkpoint-journal.json"
        self.write(
            self.journal, json.dumps({"a" * 32: hashlib.sha256(b"b" * 64).hexdigest()}).encode()
        )

    @staticmethod
    def write(path: Path, data: bytes) -> None:
        """Write a private synthetic fixture."""
        path.write_bytes(data)
        path.chmod(0o600)

    def test_inventory_and_copy(self) -> None:
        """Receipt cannot be overwritten and copy requires the original cohort."""
        with patch.object(runner, "transfer") as action:
            runner.run(self.request)
            with pytest.raises(FileExistsError):
                runner.run(self.request)
            action.assert_not_called()
            copy = replace(self.request, mode="copy", identity=self.root, backup=self.backup)
            runner.run(copy)
            assert action.call_args.kwargs["mode"] == "copy"
            runner.run(replace(copy, mode="verify", backup=None))
            assert action.call_args.kwargs["mode"] == "verify"

    def test_snapshot_identity(self) -> None:
        """Identical content cannot authorize a different snapshot for copy or verify."""
        runner.run(self.request)
        assert json.loads(self.request.receipt.read_bytes())["snapshot_id"] == "snapshot-001"
        with patch.object(runner, "transfer") as action:
            other = replace(
                self.request, snapshot_id="snapshot-002", identity=self.root, backup=self.backup
            )
            for request in (replace(other, mode="copy"), replace(other, mode="verify")):
                with pytest.raises(ValueError, match="SPI_GRAPH_MIGRATION_REFUSED"):
                    runner.run(request)
            action.assert_not_called()

    def test_reject_unsafe(self) -> None:
        """No writes after source, authority or backup mismatch."""
        runner.run(self.request)
        copy = replace(self.request, mode="copy", identity=self.root, backup=self.backup)
        with patch.object(runner, "transfer") as action:
            for bad in (
                replace(copy, backup=None),
                replace(copy, backup=copy.source),
                replace(copy, revision="b" * 40),
                replace(copy, pvc_uid="invalid"),
            ):
                with pytest.raises(ValueError, match="SPI_GRAPH_MIGRATION_REFUSED"):
                    runner.run(bad)
            self.write(self.journal, b"{}")
            with pytest.raises(ValueError, match="SPI_GRAPH_MIGRATION_REFUSED"):
                runner.run(copy)
            action.assert_not_called()
