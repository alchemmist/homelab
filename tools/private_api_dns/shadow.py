"""Render a private API DNS candidate to stdout; never publish or reload DNS."""

import json
import sys
import time
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

SITES = {"home": "10.250.0.1", "moscow": "10.250.0.40", "nl": "10.250.0.2"}
NAME = "api.socrat.alchemmist.xyz"
FRESH_SECONDS = 60
QUORUM_VOTES = 2


def fresh_reports(reports: "Mapping[str, object]", now: int) -> "Iterator[dict[str, object]]":
    """Yield at most one complete timely observation per known witness."""
    for witness in SITES:
        report = reports.get(witness)
        if not isinstance(report, dict):
            continue
        node = cast("dict[str, object]", report)
        at, ready = node.get("at"), node.get("ready")
        if type(at) is not int or not 0 <= now - at <= FRESH_SECONDS:
            continue
        if not isinstance(ready, dict) or set(ready) != set(SITES):
            continue
        if any(type(value) is not bool for value in ready.values()):
            continue
        yield node


def select(reports: "Mapping[str, object]", now: int) -> "str | None":
    """Require two distinct regional witnesses with complete, fresh observations."""
    votes: dict[str, int] = dict.fromkeys(SITES, 0)
    for report in fresh_reports(reports, now):
        ready = cast("dict[str, bool]", report["ready"])
        for site in SITES:
            votes[site] += ready[site]
    return next((site for site in SITES if votes[site] >= QUORUM_VOTES), None)


def render(site: str) -> str:
    """Return one scoped dnsmasq record with an explicit pilot TTL."""
    return f"local=/{NAME}/\nhost-record={NAME},{SITES[site]},15\n"


def main() -> int:
    """Accept a local shadow snapshot, not remote identity assertions."""
    reports = json.load(sys.stdin)
    if not isinstance(reports, dict):
        message = "Expected observations indexed by witness"
        raise ValueError(message)
    site = select(reports, int(time.time()))
    if site is None:
        print("No fresh quorum; do not replace the previous record", file=sys.stderr)
        return 2
    sys.stdout.write(render(site))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
