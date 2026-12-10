"""A failed systemd observation publishes a zero sample, never an absent one."""

import subprocess
from typing import TYPE_CHECKING

import pytest

from tools.private_api_dns import unit_metrics as metrics

if TYPE_CHECKING:
    from pathlib import Path

    from pytest import MonkeyPatch  # noqa: PT013 - annotation-only import

FAILED_SHOWPROPERTY = "LoadState=loaded\nActiveState=failed\n"
ABSENT_SHOWPROPERTY = "LoadState=not-found\nActiveState=inactive\n"


def test_failed_observation_is_not_missing(tmp_path: "Path", monkeypatch: "MonkeyPatch") -> None:
    """Systemctl failures publish an explicit zero; unobserved units never publish."""
    monkeypatch.setattr(subprocess, "check_output", lambda *_a, **_kw: FAILED_SHOWPROPERTY)
    metrics.collect(tmp_path, "home")
    p = tmp_path / "private-api-unit.prom"
    old = p.read_bytes()
    assert b'active{region="home"} 0\n' in old
    monkeypatch.setattr(subprocess, "check_output", lambda *_a, **_kw: ABSENT_SHOWPROPERTY)
    with pytest.raises(ValueError, match="NOT_OBSERVED"):
        metrics.collect(tmp_path, "home")
    assert p.read_bytes() == old
    assert list(tmp_path.iterdir()) == [p]
