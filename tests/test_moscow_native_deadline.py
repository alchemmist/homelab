"""Deadline gates for the moscow native return must never force a return."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

spec = importlib.util.spec_from_file_location(
    "deadline",
    Path(__file__).resolve().parents[1] / "ansible/scripts/moscow-native-return-deadline.py",
)
assert spec is not None
assert spec.loader is not None
d = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)


@pytest.mark.parametrize(
    "fault",
    [
        "none",
        "expired",
        "old-boot",
        "legacy",
        "uncertain",
        "busy",
        "deferred",
        "prior-marker",
        "observe-only",
        "withdrawal",
    ],
)
def test_deadline_never_forces_a_return(tmp_path: Path, fault: str) -> None:
    """Every fault kind either verifies a direct return or stops without a forced one."""
    c = Mock(
        permit=tmp_path / "cluster",
        direct_permit=tmp_path / "direct",
        marker=tmp_path / "marker",
        state={"mode": "native"},
    )
    c.marker.touch()
    relay = SimpleNamespace(
        boot_id=lambda: "boot",
        NATIVE="native",
        AGENT="agent",
        active=lambda unit: unit == "native" or fault == "busy",
    )
    t = {
        "boot": "other" if fault == "old-boot" else "boot",
        "due": 50,
        "purpose": "observe" if fault == "observe-only" else "return",
        "armed_ns": c.marker.stat().st_mtime_ns + int(fault == "prior-marker"),
    }
    if fault == "legacy":
        c.permit.touch()
    if fault == "uncertain":
        c.state["mode"] = "cold-return-needs-inspection"

    if fault == "withdrawal":
        c.state["mode"] = "hostport-withdrawal"

    def finish() -> None:
        """Advance the cluster into the kubernetes mode once the warm return runs."""
        if fault != "deferred":
            c.state["mode"] = "kubernetes"
            c.marker.unlink()

    c.warm_return.side_effect = finish
    if fault == "none":
        assert d.execute(c, relay, t, 52) == "direct-return-verified"
    else:
        with pytest.raises(RuntimeError):
            d.execute(c, relay, t, 111 if fault == "expired" else 52)
    assert c.warm_return.call_count == int(fault in ("none", "deferred"))


def test_busy_real_deadline_does_not_wait(tmp_path: Path) -> None:
    """A contended lock holder fails immediately instead of waiting on the deadline."""
    with (
        (tmp_path / "lock").open("a") as owner,
        (tmp_path / "lock").open("a") as contender,
    ):
        d.fcntl.flock(owner, d.fcntl.LOCK_EX)
        with pytest.raises(BlockingIOError):
            d.acquire(contender, observe=False)


@pytest.mark.parametrize(
    ("mem", "disk", "load", "cpus", "expected"),
    [
        (262144, 2**31, 2.0, 2, "accept"),
        (262143, 2**31, 1, 2, "reject"),
        (262144, 2**31 - 1, 1, 2, "reject"),
        (262144, 2**31, 2.01, 2, "reject"),
        (262144, 2**31, float("nan"), 2, "reject"),
    ],
)
def test_prepare_checks_cold_return_headroom(
    mem: int, disk: int, load: float, cpus: int, expected: str
) -> None:
    """The cold return resource gate accepts only real headroom."""
    if expected == "accept":
        d.resource_gate(mem, disk, load, cpus)
    else:
        with pytest.raises(RuntimeError):
            d.resource_gate(mem, disk, load, cpus)
