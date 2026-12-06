"""Build the additive renewal baseline from verified public issuance and wire reports."""

import argparse
import json
from pathlib import Path
from typing import TYPE_CHECKING

from ci.quality.entrance_renewal_wire import HISTORICAL_BASE
from ci.quality.entrance_revision_inventory import wire_matches

if TYPE_CHECKING:
    from collections.abc import Mapping

from ci.quality.syncthing_browser_wire import HOST


def additive(
    previous: "Mapping[str, Mapping[str, object]]",
    issued: "Mapping[str, Mapping[str, object]]",
    wire: object,
) -> "Mapping[str, Mapping[str, object]]":
    """Never reset an existing leaf/revision or accept a projected but unserved certificate."""
    if HOST in previous or set(issued) != set(previous) | {HOST}:
        delta = "unexpected catalog delta"
        raise ValueError(delta)
    if any(issued[h] != value for h, value in previous.items()):
        changed = "existing issuance changed; review separately"
        raise ValueError(changed)
    row = issued[HOST]
    if (
        row["revision"] != 1
        or not row["uid"]
        or row["uid"] in {v["uid"] for v in previous.values()}
    ):
        dedicated = "expected a dedicated first issuance"
        raise ValueError(dedicated)
    if not wire_matches({name: dict(row) for name, row in issued.items()}, wire):
        different = "incomplete or different entrance leaves"
        raise ValueError(different)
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
