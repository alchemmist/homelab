"""Exercise fail-closed staging with concurrently active readers."""
import io
import json
import threading
from contextlib import contextmanager

import pytest

from scripts.thanos_migration.health import HealthLease
from scripts.thanos_migration.stage import stage


def test_lease_denies_stale_future_or_unknown(tmp_path):
    path = tmp_path / 'health'
    gate = HealthLease(path, 'run', clock=lambda: 100)
    assert not gate()
    for value in (b'{', b'null', b'{}'):
        path.write_bytes(value)
        assert not gate()
    for run, timestamp, healthy, expected in (
        ('run', 99, True, True), ('run', 90, True, False),
        ('run', 101, True, False), ('other', 99, True, False),
        ('run', 99, False, False),
    ):
        path.write_text(json.dumps(dict(run_id=run, observed_at=timestamp, healthy=healthy)))
        assert gate() is expected


def test_both_workers_stop_before_publish(tmp_path):
    path = tmp_path / 'health'
    path.write_text(json.dumps(dict(run_id='run', observed_at=99, healthy=True)))
    gate = HealthLease(path, 'run', clock=lambda: 100)
    barrier = threading.Barrier(2, timeout=4)
    keys = [f'01M9841ZC2K9EPK1WHACK9WMPX/chunks/{i:06d}' for i in range(3)]
    opened = []

    class Body(io.BytesIO):
        headers = {'ETag': 'tag'}

        def read(self, size):
            barrier.wait()
            path.unlink(missing_ok=True)
            return super().read(size)

    @contextmanager
    def get(key, etag):
        opened.append(key)
        with Body(b'x') as body:
            yield body

    with pytest.raises(RuntimeError, match='paused'):
        list(stage(tmp_path, dict.fromkeys(keys, (1, 'tag')), get, gate))
    assert sorted(opened) == keys[:2]
    assert not any(p.is_file() for p in (tmp_path / 'objects').rglob('*'))
