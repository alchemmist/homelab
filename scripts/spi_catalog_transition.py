"""Check a proposed SPI policy against an independently supplied rotation plan offline."""

import argparse
import json
from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from services.spi.backend.core import Failure
    from services.spi.backend.managed_catalog import ManagedCatalog
else:
    from core import Failure
    from managed_catalog import ManagedCatalog


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError
    return fields


def _load(path: Path) -> dict[str, object]:
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique)
    if not isinstance(data, dict):
        raise TypeError
    return cast("dict[str, object]", data)


def check(before: Path, after: Path, plan: Path) -> int:
    """Permit only declared target changes and append-only same-topic aliases."""
    original = _load(before)
    candidate = _load(after)
    changes = _load(plan)
    if not changes:
        raise ValueError
    catalog = ManagedCatalog(original)
    ManagedCatalog(candidate)
    expected = deepcopy(original)
    topics = cast("dict[str, dict[str, object]]", expected["topics"])
    for key, move in changes.items():
        if not isinstance(move, dict) or set(move) != {"from", "to"}:
            raise ValueError
        number = move["to"]
        if key not in catalog.topics or type(number) is not int or number <= 0:
            raise ValueError
        topic = topics[key]
        if (
            type(move["from"]) is not int
            or move["from"] != topic["issue"]
            or topic["issue"] == number
        ):
            raise ValueError
        members = cast("list[int]", topic["members"])
        if number not in members:
            members.append(number)
        topic["issue"] = number
    if json.dumps(expected, sort_keys=True, allow_nan=False) != json.dumps(
        candidate, sort_keys=True, allow_nan=False
    ):
        raise ValueError
    return len(changes)


def main() -> int:
    """Never print policy contents or private paths on invalid input."""
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("before", "after", "plan"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    try:
        count = check(args.before, args.after, args.plan)
    except (Failure, OSError, TypeError, ValueError, RecursionError):
        print("INVALID_CATALOG_TRANSITION")
        return 2
    print(f"STRUCTURAL_MATCH changed_topics={count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
