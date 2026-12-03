"""Offline priority acceptance regression tests."""

import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "route_priority",
    Path(__file__).resolve().parents[1] / "scripts/rustfs/check_route_priority.py",
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def route(priority="155", name="rustfs-public-reader", namespace="identity"):
    return {"kind": "Ingress", "metadata": {
        "name": name, "namespace": namespace,
        "annotations": {MODULE.ANNOTATION: priority},
    }}


def test_priority_parity():
    assert MODULE.check(route(), route()) == []


def test_historical_drift_and_competing_route():
    assert MODULE.check(route(), route("160"))
    snapshot = {"kind": "List", "items": [route(), route(
        "160", "rustfs-public-files", "rustfs")]}
    assert MODULE.check(route(), snapshot) == [
        "rustfs/rustfs-public-files: priority mismatch or missing route"]


def test_missing_route():
    assert MODULE.check(route(), route(name="other"))


@pytest.mark.parametrize("priority", [None, 155, "", "-1", "auto"])
def test_invalid_priority(priority):
    with pytest.raises(ValueError):
        MODULE.priorities(route(priority))


def test_duplicate_and_empty_snapshots():
    for items in ([], [route(), route()]):
        with pytest.raises(ValueError):
            MODULE.priorities({"kind": "List", "items": items})


@pytest.mark.parametrize("snapshot", [None, [], "Ingress", {"kind": "List", "items": [None]}])
def test_non_object_snapshots_fail_closed(snapshot):
    with pytest.raises(ValueError):
        MODULE.priorities(snapshot)
