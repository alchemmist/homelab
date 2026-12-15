"""Exercise the offline transition CLI against synthetic successors; never contact GitHub."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "services/spi/backend"
SCRIPT = ROOT / "scripts/spi_catalog_transition.py"
POLICY = (BACKEND / "managed_catalog.json").read_text()
PLAN = '{"review":{"from":17,"to":90001},"probes":{"from":50,"to":90002}}'


def _run(tmp_path: Path, before: str, after: str, plan: str, *, valid: bool) -> None:
    files = [tmp_path / name for name in ("private-before", "private-after", "private-plan")]
    for path, data in zip(files, (before, after, plan), strict=True):
        path.write_text(data)
    result = subprocess.run(
        [sys.executable, str(SCRIPT), *files],
        env={"PYTHONPATH": str(BACKEND)},
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert not result.stderr
    assert result.returncode == (0 if valid else 2)
    assert result.stdout.strip() == (
        "STRUCTURAL_MATCH changed_topics=2" if valid else "INVALID_CATALOG_TRANSITION"
    )


def _rotate() -> str:
    data = json.loads(POLICY)
    for topic, move in json.loads(PLAN).items():
        row = data["topics"][topic]
        row["members"].append(move["to"])
        row["issue"] = move["to"]
    return json.dumps(data)


def test_rollback_must_retain_successor_aliases(tmp_path: Path) -> None:
    rotated = _rotate()
    _run(tmp_path, POLICY, rotated, PLAN, valid=True)
    restored = json.loads(rotated)
    reverse = {}
    for key, move in json.loads(PLAN).items():
        restored["topics"][key]["issue"] = move["from"]
        reverse[key] = {"from": move["to"], "to": move["from"]}
    _run(tmp_path, rotated, json.dumps(restored), json.dumps(reverse), valid=True)
    _run(tmp_path, rotated, POLICY, json.dumps(reverse), valid=False)


@pytest.mark.parametrize("case", ["lost", "moved", "title", "unplanned", "duplicate", "extra"])
def test_reject_policy_drift(tmp_path: Path, case: str) -> None:
    data = json.loads(_rotate())
    topics = data["topics"]
    if case in ("lost", "moved"):
        topics["review"]["members"].remove(17)
        if case == "moved":
            topics["probes"]["members"].append(17)
    elif case == "title":
        topics["network"]["title"] = "private"
    elif case == "unplanned":
        topics["probes"] = json.loads(POLICY)["topics"]["probes"]
    elif case == "extra":
        topics["network"]["members"].append(90003)
    candidate = json.dumps(data)
    if case == "duplicate":
        candidate = candidate.replace('"version": 1', '"version": 2, "version": 1')
    _run(tmp_path, POLICY, candidate, PLAN, valid=False)


@pytest.mark.parametrize(
    "plan",
    [
        "{}",
        "null",
        PLAN.replace("17", "18"),
        PLAN.replace("90001", "true"),
        PLAN.replace('"from":17', '"from":18,"from":17'),
        PLAN.replace("90001", "90002"),
    ],
)
def test_reject_invalid_plan(tmp_path: Path, plan: str) -> None:
    _run(tmp_path, POLICY, _rotate(), plan, valid=False)


@pytest.mark.parametrize("move", [[17, 90001], 17, None])
def test_non_object_move_is_the_only_plan_change(tmp_path: Path, move: object) -> None:
    plan = json.loads(PLAN)
    plan["review"] = move
    _run(tmp_path, POLICY, _rotate(), json.dumps(plan), valid=False)
