"""Exercise bounded recovery without a cluster or credentials."""

import io
from collections.abc import Iterator, Mapping
from contextlib import closing, contextmanager
from pathlib import Path
from typing import override
from unittest.mock import Mock

import pytest

from scripts.thanos_migration.stage import Response, stage

KEY = "01M9841ZC2K9EPK1WHACK9WMPX/index"
ROWS = {KEY: (3, "v1")}


class Body(io.BytesIO):
    """Interrupt a stream after one byte when requested."""

    headers: Mapping[str, str] = {"ETag": "v1"}
    interrupt = False

    @override
    def read(self, size: int | None = None) -> bytes:
        """Model a socket timeout during the body, not the initial GET."""
        if self.interrupt and self.tell():
            raise TimeoutError
        return super().read(1)


def test_retry_and_resume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A clean restart needs no network; conflicts never trigger overwrite."""
    monkeypatch.setattr("scripts.thanos_migration.stage.time.sleep", lambda _: None)
    calls = []

    @contextmanager
    def get(key: str, etag: str) -> Iterator[Response]:
        calls.append((key, etag))
        with Body(b"abc") as body:
            body.interrupt = len(calls) == 1
            yield body

    first = list(stage(tmp_path, ROWS, get, lambda: True))
    assert calls == [(KEY, "v1")] * 2
    offline = Mock(side_effect=AssertionError)
    assert list(stage(tmp_path, ROWS, offline, lambda: True)) == first
    with pytest.raises(ValueError, match="stale staging receipt"):
        list(stage(tmp_path, {KEY: (3, "v2")}, offline, lambda: True))
    target = tmp_path / "objects" / KEY
    target.write_bytes(b"bad")
    with pytest.raises(ValueError, match="staged content changed"):
        list(stage(tmp_path, ROWS, offline, lambda: True))
    assert target.read_bytes() == b"bad"


@pytest.mark.parametrize("lose_lease", [True, False])
def test_timeout_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lose_lease: bool
) -> None:
    """An expired lease vetoes retries; permanent failure leaves no evidence."""
    monkeypatch.setattr("scripts.thanos_migration.stage.time.sleep", lambda _: None)
    attempts = []

    @contextmanager
    def get(key: str, etag: str) -> Iterator[Response]:
        with Body(b"abc") as body:
            body.interrupt = True
            try:
                yield body
            finally:
                attempts.append((key, etag))

    with pytest.raises(RuntimeError if lose_lease else TimeoutError):
        list(stage(tmp_path, ROWS, get, lambda: not (lose_lease and attempts)))
    assert len(attempts) == (1 if lose_lease else 3)
    assert not list((tmp_path / "staging-evidence").iterdir())
    assert not list((tmp_path / "objects" / KEY).parent.iterdir())


def test_early_close_limits_work(tmp_path: Path) -> None:
    """Closing a batch after one result must not drain the source inventory."""
    keys = [KEY.replace("index", f"chunks/{i:06d}") for i in range(20)]
    opened = []

    @contextmanager
    def get(key: str, _etag: str) -> Iterator[Response]:
        opened.append(key)
        with Body(b"abc") as body:
            yield body

    with closing(
        stage(tmp_path, dict.fromkeys(keys, (3, "v1")), get, lambda: True)
    ) as reader:
        assert next(reader)[0] == keys[0]
    assert set(opened) <= set(keys[:2])
