"""Synthetic graph spool transfer with no external storage access."""

import datetime
import errno
import os
import tempfile
import unittest
from pathlib import Path
from typing import TYPE_CHECKING, override
from unittest.mock import Mock, patch

import pytest
from test_graph_contract import png

if TYPE_CHECKING:
    from services.spi.backend import graph_backfill as migration
    from services.spi.tests.backend.test_graph_checkpoints import CAPTURE, EVENT, RENDER
else:
    import graph_backfill as migration
    from test_graph_checkpoints import CAPTURE, EVENT, RENDER


class GraphBackfill(unittest.TestCase):
    """Use actual files, bounded validators and a mocked checkpoint adapter."""

    @override
    def setUp(self) -> None:
        """Include a capture-only event, as occurs when PNG storage is exhausted."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for event in (EVENT, RENDER):
            directory = self.root / event
            directory.mkdir(mode=0o700)
            self.write(directory / "capture.json", CAPTURE)
        self.image = self.root / EVENT / (RENDER + ".png")
        self.data = png()
        self.write(self.image, self.data)
        self.client = Mock()
        self.expected = migration.digest(migration.inventory(self.root))

    @staticmethod
    def write(path: Path, data: bytes) -> None:
        """Write only private test data."""
        path.write_bytes(data)
        path.chmod(0o600)

    def test_relative_root(self) -> None:
        """Never depend on the caller's working directory between inventory passes."""
        with pytest.raises(ValueError, match="GRAPH_BACKFILL_REFUSED"):
            migration.inventory(Path("graphs"))

    def test_device_boundary(self) -> None:
        """Stop before opening children of an event on another filesystem."""
        info = self.root.stat()
        foreign = Mock(st_dev=info.st_dev + 1)
        with (
            patch.object(os, "fstat", side_effect=[info, foreign, info]),
            pytest.raises(ValueError, match="GRAPH_BACKFILL_REFUSED"),
        ):
            migration.inventory(self.root)

    def test_count_mismatch(self) -> None:
        """Both a truncated and extended second scan return the stable refusal code."""
        entries = migration.inventory(self.root)
        for changed in (entries[:-1], [*entries, entries[-1]]):
            self.client.load.side_effect = [
                (CAPTURE, None),
                (self.data, entries[1].collected),
                (CAPTURE, None),
            ]
            with (
                patch.object(migration, "inventory", return_value=changed),
                pytest.raises(ValueError, match="GRAPH_BACKFILL_REFUSED"),
            ):
                migration.transfer(
                    self.root, self.client, expected=migration.digest(changed), mode="verify"
                )

    def test_roundtrip(self) -> None:
        """Never upload on verification; preserve references, capture-only records and mtime."""
        timestamp = datetime.datetime.fromtimestamp(
            self.image.stat().st_mtime, datetime.UTC
        ).isoformat()
        objects: dict[tuple[str, str | None], tuple[bytes, str | None]] = {}

        def save(event: str, render: str | None, data: bytes, when: str | None) -> None:
            """Require matching retries."""
            assert objects.setdefault((event, render), (data, when)) == (data, when)

        self.client.save.side_effect = save
        self.client.load.side_effect = lambda event, render: objects.get((event, render))
        for _ in range(2):
            migration.transfer(self.root, self.client, expected=self.expected, mode="copy")
        assert objects == {
            (EVENT, None): (CAPTURE, None),
            (EVENT, RENDER): (self.data, timestamp),
            (RENDER, None): (CAPTURE, None),
        }
        self.client.reset_mock()
        migration.transfer(self.root, self.client, expected=self.expected, mode="verify")
        self.client.save.assert_not_called()
        assert self.image.read_bytes() == self.data

    def test_refuse_drift(self) -> None:
        """Changed timestamps invalidate the receipt before the first upload."""
        os.utime(self.image, (1, 1))
        with pytest.raises(ValueError, match="GRAPH_BACKFILL_REFUSED"):
            migration.transfer(self.root, self.client, expected=self.expected, mode="copy")
        assert not self.client.mock_calls

    def test_changed_during_copy(self) -> None:
        """Stop before publishing a PNG if its mtime shifts after inventory."""

        def change(*_args: object) -> tuple[bytes, None]:
            """Move the timestamp of a not-yet-read file."""
            os.utime(self.image, (1, 1))
            return CAPTURE, None

        self.client.load.side_effect = change
        with pytest.raises(ValueError, match="GRAPH_BACKFILL_REFUSED"):
            migration.transfer(self.root, self.client, expected=self.expected, mode="copy")
        self.client.save.assert_called_once_with(EVENT, None, CAPTURE, None)

    def test_final_scan_detects_late_source_change(self) -> None:
        """Detect drift in an already verified event while reading the last capture."""
        timestamp = datetime.datetime.fromtimestamp(self.image.stat().st_mtime, datetime.UTC)

        def load(event: str, render: str | None) -> tuple[bytes, str | None]:
            """Change the first event only once its directory has closed."""
            if event == RENDER:
                os.utime(self.image, (1, 1))
            if render is not None:
                return self.data, timestamp.isoformat()
            return CAPTURE, None

        self.client.load.side_effect = load
        with pytest.raises(ValueError, match="GRAPH_BACKFILL_REFUSED"):
            migration.transfer(self.root, self.client, expected=self.expected, mode="verify")
        self.client.save.assert_not_called()

    def test_bad_readback(self) -> None:
        """Missing or altered checkpoint data must stop a copy immediately."""
        self.client.load.return_value = None
        with pytest.raises(ValueError, match="GRAPH_BACKFILL_REFUSED"):
            migration.transfer(self.root, self.client, expected=self.expected, mode="copy")
        self.client.save.assert_called_once_with(EVENT, None, CAPTURE, None)

    def test_unsafe_source(self) -> None:
        """Reject nonprivate files, symlinks, hardlinks and absent captures before writes."""
        self.image.chmod(0o644)
        with pytest.raises(ValueError, match="GRAPH_BACKFILL_REFUSED"):
            migration.inventory(self.root)
        self.image.chmod(0o600)
        other = self.root / RENDER / self.image.name
        other.hardlink_to(self.image)
        with pytest.raises(ValueError, match="GRAPH_BACKFILL_REFUSED"):
            migration.inventory(self.root)
        other.unlink()
        other.symlink_to(self.image)
        with pytest.raises(OSError, match=r".+") as exc:
            migration.inventory(self.root)
        assert exc.value.errno == errno.ELOOP
        other.unlink()
        (self.root / RENDER / "capture.json").unlink()
        with pytest.raises(ValueError, match="GRAPH_BACKFILL_REFUSED"):
            migration.transfer(self.root, self.client, expected=self.expected, mode="copy")
        assert not self.client.mock_calls
