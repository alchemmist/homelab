"""Hard-linked textfile canary stays bounded, exclusive and never half-removed."""

from pathlib import Path

import pytest

from tools.private_api_dns import textfile_canary as t

HOLD_WINDOW_SECONDS = 120


def test_publish_bounded_and_exclusive(tmp_path: Path) -> None:
    """The exclusive hold publishes once for the reviewed window, then cleans up."""
    token = "ab" * 16

    def during(seconds: float) -> None:
        """Run inside the held window: assert the cadence and the exclusive lock."""
        assert seconds == HOLD_WINDOW_SECONDS
        (f,) = tmp_path.glob("*.prom")
        assert t.METRIC in f.read_text()
        with pytest.raises(FileExistsError):
            t.publish(tmp_path, token, lambda _s: None)
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        t.publish(tmp_path, token, during)
    assert not list(tmp_path.iterdir())


def test_replacement_is_not_removed(tmp_path: Path) -> None:
    """A worker replacing the published canary keeps its file out of our cleanup."""
    token = "11" * 16

    def replace(_seconds: float) -> None:
        """Swap the canary content mid-hold."""
        (f,) = tmp_path.glob("*.prom")
        f.unlink()
        f.write_text("other")

    with pytest.raises(ValueError, match="REPLACED"):
        t.publish(tmp_path, token, replace)
    assert next(tmp_path.iterdir()).read_text() == "other"
