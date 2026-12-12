"""Select a Wishlist entrance from two independent, current witness rounds."""

import argparse
from pathlib import Path

SITES = ("home", "moscow", "nl")
WITNESS_COLUMNS = 2


def select(first: str, second: str) -> str:
    """Require positive agreement; never treat missing evidence as failure."""
    rounds = []
    for raw in (first, second):
        rows = [line.split() for line in raw.splitlines()]
        if len(rows) != len(SITES) or any(
            len(row) != WITNESS_COLUMNS or row[0] != site or row[1] not in ("up", "down")
            for site, row in zip(SITES, rows, strict=True)
        ):
            msg = "Incomplete witness round"
            raise ValueError(msg)
        rounds.append(dict(rows))
    for site in SITES:
        if all(result[site] == "up" for result in rounds):
            return site
    msg = "No commonly reachable entrance; retain decision and alert"
    raise ValueError(msg)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("witness", type=Path, nargs=2)
    args = parser.parse_args()
    print(select(*(path.read_text() for path in args.witness)))
