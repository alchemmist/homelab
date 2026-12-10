import pytest

from tools.private_api_dns import unit_metrics as metrics


def test_failed_observation_is_not_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(
        metrics.subprocess,
        "check_output",
        lambda *a, **kw: "LoadState=loaded\nActiveState=failed\n",
    )
    metrics.collect(tmp_path, "home")
    p = tmp_path / "private-api-unit.prom"
    old = p.read_bytes()
    assert b'active{region="home"} 0\n' in old
    monkeypatch.setattr(
        metrics.subprocess,
        "check_output",
        lambda *a, **kw: "LoadState=not-found\nActiveState=inactive\n",
    )
    with pytest.raises(ValueError, match="NOT_OBSERVED"):
        metrics.collect(tmp_path, "home")
    assert p.read_bytes() == old and list(tmp_path.iterdir()) == [p]
