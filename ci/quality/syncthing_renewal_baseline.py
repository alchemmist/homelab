"""Build the additive renewal baseline from verified public issuance and wire reports."""

import argparse
import json
from pathlib import Path

from ci.quality.entrance_renewal_wire import HISTORICAL_BASE
from ci.quality.entrance_revision_inventory import wire_matches
from ci.quality.syncthing_browser_wire import HOST


def additive(previous, issued, wire):
    """Never reset an existing leaf/revision or accept a projected but unserved certificate."""
    if HOST in previous or set(issued) != set(previous) | {HOST}:
        raise ValueError("unexpected catalog delta")
    if any(issued[h] != value for h, value in previous.items()):
        raise ValueError("existing issuance changed; review separately")
    row = issued[HOST]
    if (
        row["revision"] != 1
        or not row["uid"]
        or row["uid"] in {v["uid"] for v in previous.values()}
    ):
        raise ValueError("expected a dedicated first issuance")
    if not wire_matches(issued, wire):
        raise ValueError("incomplete or different entrance leaves")
    return issued


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("issued", type=Path)
    parser.add_argument("wire", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            additive(
                json.loads(HISTORICAL_BASE.read_text()),
                json.loads(args.issued.read_text()),
                json.loads(args.wire.read_text()),
            ),
            indent=2,
            sort_keys=True,
        )
    )
