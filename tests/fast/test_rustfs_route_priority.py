"""Offline priority acceptance regression tests."""

import importlib.util
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest

if TYPE_CHECKING:

    class RoutePriorityModule:
        """Typed view of the route checker loaded from disk."""

        ANNOTATION: str

        def priorities(self, document: object) -> "dict[tuple[str, str], int]":
            """Map each ingress identity to its declared priority."""
            ...

        def check(self, desired: object, observed: object) -> "list[str]":
            """Report every drift between the desired and observed route sets."""
            ...


SOURCE = Path(__file__).resolve().parents[2] / "scripts/rustfs/check_route_priority.py"
SPEC = importlib.util.spec_from_file_location("route_priority", SOURCE)
assert SPEC is not None
assert SPEC.loader is not None
LOADED = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(LOADED)
MODULE = cast("RoutePriorityModule", LOADED)


def route(
    priority: object = "155",
    name: str = "rustfs-public-reader",
    namespace: str = "identity",
) -> "dict[str, object]":
    """Build one annotated Ingress-like document for the checker."""
    return {
        "kind": "Ingress",
        "metadata": {
            "name": name,
            "namespace": namespace,
            "annotations": {MODULE.ANNOTATION: priority},
        },
    }


def test_priority_parity() -> None:
    """Identical desired and observed snapshots report no drift."""
    assert MODULE.check(route(), route()) == []


def test_historical_drift_and_competing_route() -> None:
    """A raised competing route and a historical snapshot both report drift."""
    assert MODULE.check(route(), route("160"))
    snapshot = {
        "kind": "List",
        "items": [route(), route("160", "rustfs-public-files", "rustfs")],
    }
    assert MODULE.check(route(), snapshot) == [
        "rustfs/rustfs-public-files: priority mismatch or missing route"
    ]


def test_missing_route() -> None:
    """A renamed route counts as drift."""
    assert MODULE.check(route(), route(name="other"))


@pytest.mark.parametrize("priority", [None, 155, "", "-1", "auto"])
def test_invalid_priority(priority: object) -> None:
    """Non-decimal priorities are rejected outright."""
    with pytest.raises(ValueError, match="explicit decimal priority required"):
        MODULE.priorities(route(priority))


def test_duplicate_and_empty_snapshots() -> None:
    """Empty snapshots and duplicate identities are both rejected."""
    for items in ([], [route(), route()]):
        with pytest.raises(ValueError, match=r"empty or invalid|duplicate"):
            MODULE.priorities({"kind": "List", "items": items})


@pytest.mark.parametrize("snapshot", [None, [], "Ingress"])
def test_non_object_snapshots_fail_closed(snapshot: object) -> None:
    """Snapshots that are not mapping objects fail closed with a type error."""
    with pytest.raises(TypeError, match="snapshot must be an object"):
        MODULE.priorities(snapshot)


def test_non_ingress_list_items_fail_closed() -> None:
    """A List snapshot containing non-Ingress items fails closed."""
    with pytest.raises(ValueError, match="snapshot must contain only Ingress objects"):
        MODULE.priorities({"kind": "List", "items": [None]})
