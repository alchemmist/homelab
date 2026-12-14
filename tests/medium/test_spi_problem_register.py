"""Verify the frozen public priority projection without accessing private reports."""

import hashlib
import re
from collections import Counter
from datetime import date
from pathlib import Path

REGISTER = Path(__file__).resolve().parents[2] / "docs/observability/alerting/problem-register.md"
LINK = re.compile(
    r"\[([CH])(\d+)\]\(https://github\.com/alchemmist/homelab/issues/17#issuecomment-(\d+)\)"
)
DIGEST = "514f793fdbe9f1bf773ae89bdb8a0abd8118130f49eb6537b30530953238b763"


def test_frozen_priority_routes() -> None:
    text, boundary, _ = REGISTER.read_text().partition("\n## Accounting and reproduction\n")
    assert boundary
    records: dict[str, str] = {}
    counts: Counter[str] = Counter()
    gates = set(re.findall(r"^\| (#\d+) \| [^|]+ \|$", text, re.MULTILINE))
    for line in text.splitlines():
        if not line.startswith("| #") or line.count("|") == 3:
            continue
        issue, signal, status, first, last, count, links = [
            cell.strip() for cell in line.strip("|").split("|")
        ]
        assert issue in gates
        assert status in {"Active", "Gap"}
        assert (
            date(2026, 11, 3)
            <= date.fromisoformat(first)
            <= date.fromisoformat(last)
            <= date(2026, 12, 13)
        )
        assert len(links.split()) == int(count) > 0
        for index, link in enumerate(links.split(), 1):
            match = LINK.fullmatch(link)
            assert match
            level, ordinal, number = match.groups()
            assert int(ordinal) == index
            assert number not in records
            counts[level] += 1
            records[number] = f"{number}:{level}:{signal}:{issue}"
    assert counts == {"C": 62, "H": 209}
    assert hashlib.sha256("\n".join(sorted(records.values())).encode()).hexdigest() == DIGEST
