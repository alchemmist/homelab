"""Read current GitHub issue metadata independently of the SPI publication worker."""

import json
import subprocess
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from services.spi.backend.managed_catalog import (
        ANCHOR_COMMENT_CEILING,
        ManagedCatalog,
        valid_topic_marker,
    )
else:
    from managed_catalog import ANCHOR_COMMENT_CEILING, ManagedCatalog, valid_topic_marker

PREPARE = 2000


@dataclass(frozen=True)
class Capacity:
    """Only fixed catalog labels and validated nonnegative counts leave the probe."""

    topic: str
    issue: int
    status: str
    comments: int | None = None
    remaining: int | None = None


def query(catalog: ManagedCatalog) -> str:
    """Select issues, not issueOrPullRequest; never request comment nodes."""
    fields = " ".join(
        f"a{n}:issue(number:{n}){{number state locked title body comments{{totalCount}}}}"
        for n in sorted(catalog.by_issue)
    )
    return (
        'query { repository(owner:"alchemmist",name:"homelab") { nameWithOwner ' + fields + " } }"
    )


def inspect_anchor(topic: str, number: int, row: object) -> Capacity:
    """Ignore unexpected data and fail closed on partial responses."""
    invalid = Capacity(topic, number, "invalid")
    if not isinstance(row, dict):
        return invalid
    body = row.get("body")
    title = row.get("title")
    comments = row.get("comments")
    if (
        type(row.get("number")) is not int
        or row["number"] != number
        or row.get("state") != "OPEN"
        or type(row.get("locked")) is not bool
        or not isinstance(title, str)
        or not title.startswith("[SPI]")
        or not valid_topic_marker(body, topic)
        or not isinstance(comments, dict)
    ):
        return invalid
    count = comments.get("totalCount")
    if type(count) is not int or count < 0:
        return invalid
    status = "ok"
    if row["locked"]:
        status = "locked"
    elif count >= ANCHOR_COMMENT_CEILING:
        status = "full"
    elif count >= PREPARE:
        status = "rotate"
    return Capacity(topic, number, status, count, max(0, ANCHOR_COMMENT_CEILING - count))


def report(catalog: ManagedCatalog, response: object) -> tuple[int, list[Capacity]]:
    """Return 0 for normal, 1 for planning, 2 for blocked or unknown coverage."""
    if not isinstance(response, dict) or "errors" in response:
        return 2, []
    data = response.get("data")
    repo = data.get("repository") if isinstance(data, dict) else None
    if not isinstance(repo, dict) or repo.get("nameWithOwner") != "alchemmist/homelab":
        return 2, []
    rows = [
        inspect_anchor(topic, n, repo.get(f"a{n}")) for n, topic in sorted(catalog.by_issue.items())
    ]
    levels = {"ok": 0, "rotate": 1, "invalid": 2, "locked": 2, "full": 2}
    return max((levels[r.status] for r in rows), default=2), rows


def main() -> int:
    """Use existing gh authorization for a single fixed read, never log responses."""
    catalog = ManagedCatalog()
    try:
        result = subprocess.run(
            ["gh", "api", "--hostname", "github.com", "graphql", "-f", "query=" + query(catalog)],
            capture_output=True,
            timeout=30,
            check=True,
        )
        status, rows = report(catalog, json.loads(result.stdout))
    except (OSError, ValueError, subprocess.SubprocessError):
        status, rows = 2, []
    coverage = "unavailable"
    if rows:
        coverage = "partial" if any(row.status == "invalid" for row in rows) else "complete"
    print(
        json.dumps(
            {
                "observed_at": datetime.now(UTC).isoformat(),
                "status": status,
                "coverage": coverage,
                "anchors": [asdict(row) for row in rows],
            }
        )
    )
    return status


if __name__ == "__main__":
    raise SystemExit(main())
