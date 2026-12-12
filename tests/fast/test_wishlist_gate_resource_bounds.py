"""The wishlist handoff gate init container has resource bounds.

kube-linter attributes unset CPU/memory findings to the workload but names the
real container in the diagnostic. For the wishlist release the offender is the
`require-imported-wishlist` handoff gate (the deployed render opens a single
Postgres connection), never the app container, which already carries a budget.

The bound mirrors the reviewed number already merged for the identical gate
class (spi-triage `require-existing-spi`, which also opens one database
connection on the app image). The non-deployed SQLite variant
`require-existing-wishlist` gets the file-check number merged for
open-terminal/open-webui, so both template branches stay bounded.
"""

import pathlib
from typing import cast

import yaml

from ci.quality.common import command

ROOT = pathlib.Path(__file__).resolve().parents[2]
CHART = ROOT / "charts" / "wishlist"


def _pod(*extra: str) -> dict[str, object]:
    """Render the wishlist Deployment pod spec once."""
    args = ["helm", "template", "wishlist", str(CHART), "--namespace", "wishlist"]
    args += list(extra)
    output = command(args, timeout=180)
    for doc in yaml.safe_load_all(output.stdout):
        entry = cast("dict[str, object]", doc)
        if (
            doc
            and entry.get("kind") == "Deployment"
            and cast("dict[str, object]", entry["metadata"])["name"] == "wishlist"
        ):
            spec = cast("dict[str, object]", entry["spec"])
            template = cast("dict[str, object]", spec["template"])
            return cast("dict[str, object]", template["spec"])
    not_found = "wishlist Deployment not found"
    raise AssertionError(not_found)


def _bounded(init: dict[str, object]) -> None:
    """Require both a CPU and a memory entry on either side of the budget."""
    resources = cast("dict[str, object]", init["resources"])
    requests = cast("dict[str, object]", resources["requests"])
    limits = cast("dict[str, object]", resources["limits"])
    assert "cpu" in requests, init["name"]
    assert "memory" in requests, init["name"]
    assert "cpu" in limits, init["name"]
    assert "memory" in limits, init["name"]


def test_deployed_handoff_gate_is_bounded() -> None:
    """The deployed Postgres handoff gate carries a resource budget."""
    pod = _pod("--values", str(ROOT / "deploy" / "wishlist" / "values.yaml"))
    init = next(
        c
        for c in cast("list[dict[str, object]]", pod["initContainers"])
        if c["name"] == "require-imported-wishlist"
    )
    _bounded(init)


def test_sqlite_handoff_gate_is_bounded() -> None:
    """The SQLite handoff gate carries a resource budget too."""
    pod = _pod("--set", "postgresEnabled=false,persistence.requireExistingData=true")
    init = next(
        c
        for c in cast("list[dict[str, object]]", pod["initContainers"])
        if c["name"] == "require-existing-wishlist"
    )
    _bounded(init)
