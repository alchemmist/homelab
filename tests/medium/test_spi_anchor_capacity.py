"""Run the standalone capacity CLI with a synthetic GitHub executable and no credentials."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "services/spi/backend"
SCRIPT = ROOT / "scripts/spi_anchor_capacity.py"


def run(
    tmp_path: Path, change: dict[str, object], mode: str = "read"
) -> tuple[int, dict[str, object]]:
    policy = json.loads((BACKEND / "managed_catalog.json").read_text())
    repo: dict[str, object] = {"nameWithOwner": "alchemmist/homelab"}
    for key, topic in policy["topics"].items():
        n = topic["issue"]
        row = {
            "number": n,
            "state": "OPEN",
            "locked": False,
            "title": "[SPI] fixture",
            "body": f"PRIVATE\r\n<!-- socrat-spi-catalog:v1:{key} -->",
            "comments": {"totalCount": 0},
        }
        if key == "review":
            row.update(change)
        repo[f"a{n}"] = row
    response: dict[str, object] = {"data": {"repository": repo}}
    if mode == "partial":
        response["errors"] = [{"message": "PRIVATE"}]
    if mode == "missing":
        del repo["a17"]
    if mode == "wrong_repo":
        repo["nameWithOwner"] = "other/repo"
    fake = tmp_path / "gh"
    fake.write_text(
        f"#!{sys.executable}\nimport sys\n"
        'assert sys.argv[1:6]==["api","--hostname","github.com","graphql","-f"]\n'
        'assert sys.argv[6].startswith("query=query {") and sys.argv[6].count(":issue(")==20\n'
        'assert "mutation" not in sys.argv[6] and "nodes" not in sys.argv[6]\n'
        f"print({json.dumps(response)!r})\n"
        f"sys.exit({int(mode == 'failure')})\n"
    )
    fake.chmod(0o700)
    result = subprocess.run(
        [sys.executable, str(SCRIPT)],
        capture_output=True,
        env={"PATH": str(tmp_path), "PYTHONPATH": str(BACKEND)},
        check=False,
        text=True,
        timeout=10,
    )
    assert "PRIVATE" not in result.stdout + result.stderr
    return result.returncode, json.loads(result.stdout)


@pytest.mark.parametrize(
    ("count", "status", "code"),
    [
        (1999, "ok", 0),
        (2000, "rotate", 1),
        (2499, "rotate", 1),
        (2500, "full", 2),
        (2501, "full", 2),
        (-1, "invalid", 2),
        (True, "invalid", 2),
    ],
)
def test_boundaries(tmp_path: Path, count: int, status: str, code: int) -> None:
    actual, result = run(tmp_path, {"comments": {"totalCount": count}})
    assert actual == code == result["status"]
    assert result["coverage"] == ("partial" if status == "invalid" else "complete")
    anchors = result["anchors"]
    assert isinstance(anchors, list) and len(anchors) == 20
    (review,) = [row for row in anchors if row["topic"] == "review"]
    assert review["status"] == status
    assert review["remaining"] == (None if status == "invalid" else max(0, 2500 - count))


@pytest.mark.parametrize(
    ("mode", "change"),
    [
        ("failure", {}),
        ("missing", {}),
        ("wrong_repo", {}),
        ("partial", {}),
        ("read", {"state": "CLOSED"}),
        ("read", {"locked": True}),
        ("read", {"body": "PRIVATE"}),
        ("read", {"body": "> <!-- socrat-spi-catalog:v1:review -->"}),
        (
            "read",
            {
                "body": "<!-- socrat-spi-catalog:v1:review -->\n"
                "<!-- socrat-spi-catalog:v1:probes -->"
            },
        ),
        ("read", {"number": 7}),
    ],
)
def test_unverified_capacity_fails_closed(
    tmp_path: Path, mode: str, change: dict[str, object]
) -> None:
    actual, result = run(tmp_path, change, mode)
    assert actual == result["status"] == 2
    if mode in {"failure", "wrong_repo", "partial"}:
        assert result["coverage"] == "unavailable"
        assert result["anchors"] == []
    elif "locked" in change:
        assert result["coverage"] == "complete"
    else:
        assert result["coverage"] == "partial"
