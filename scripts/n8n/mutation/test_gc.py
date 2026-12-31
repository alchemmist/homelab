"""Exercise live cleanup, links, fault handling and worker handoff."""

import contextlib
import fcntl
import os
import tempfile
import unittest
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

if TYPE_CHECKING:
    from scripts.n8n.mutation import sandbox_gc as gc
else:
    import sandbox_gc as gc


def fixture(path: Path) -> Path:
    """Construct an aged test database pair."""
    path.mkdir(parents=True)
    for name in ("test.db", ".auth_secret"):
        (path / name).write_bytes(b"test")
        os.utime(path / name, (1, 1))
    os.utime(path, (1, 1))
    return path


class Cleanup(unittest.TestCase):
    """The workflow may request only a locally safe operation."""

    def test_running(self) -> None:
        """Protect open, recent, foreign and linked data even on network failure."""
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(gc, "ROOT", Path(tmp)),
            patch.object(gc, "request", side_effect=ConnectionError),
        ):
            root = Path(tmp) / "sandbox"
            old = fixture(root / "tmp12345678")
            nested = fixture(root / "stage.1234567890" / "tmp12345678")
            busy = fixture(root / "tmpaaaaaaaa")
            recent = fixture(root / "tmpbbbbbbbb")
            (recent / "test.db").touch()
            other = fixture(Path(tmp) / "outside")
            (root / "stage.aaaaaaaaaa").symlink_to(other)
            (root / "tmpcccccccc").symlink_to(other)
            linked = fixture(root / "tmpdddddddd")
            (root / "link").hardlink_to(linked / "test.db")
            guard = (
                contextlib.nullcontext()
                if Path("/proc/self/fd").exists()
                else patch.object(gc, "busy_dirs", return_value={busy.name})
            )
            with guard, (busy / "test.db").open("rb"):
                gc.collect()
            if old.exists() or nested.exists():
                self.fail("Orphan left behind")
            for path in (other, recent, busy, linked):
                if not (path / "test.db").exists():
                    self.fail("Protected fixture deleted")

    def test_idle(self) -> None:
        """Only delete the sandbox under exclusive lock, preserving the ledger."""
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(gc, "ROOT", Path(tmp)),
            patch.object(gc, "request", return_value="sandbox") as request,
        ):
            root = Path(tmp) / "sandbox"
            root.mkdir()
            ledger = Path(tmp) / "run.state"
            ledger.touch()
            (root / "link").symlink_to(ledger)
            with (Path(tmp) / "lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                try:
                    gc.collect()
                except ValueError:
                    pass
                else:
                    self.fail("Accepted unsafe action")
                fcntl.flock(lock, fcntl.LOCK_UN)

                def race(*, active: bool) -> str:
                    if active:
                        self.fail("Lock leaked")
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    return "sandbox"

                request.side_effect = race
                gc.collect()
                if not root.exists():
                    self.fail("Lock race")
            request.side_effect = None
            gc.collect()
            if root.exists():
                self.fail("Idle tree left behind")
            if not ledger.exists():
                self.fail("Ledger deleted")
