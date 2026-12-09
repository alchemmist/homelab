"""Render a private API DNS candidate to stdout; never publish or reload DNS."""

import json
import sys
import time
from collections.abc import Mapping

SITES = {'home': '10.250.0.1', 'moscow': '10.250.0.40', 'nl': '10.250.0.2'}
NAME = 'api.socrat.alchemmist.xyz'


def fresh_reports(reports: Mapping, now: int):
    """Yield at most one complete timely observation per known witness."""
    for witness in SITES:
        report = reports.get(witness)
        if not isinstance(report, dict):
            continue
        at, ready = report.get('at'), report.get('ready')
        if type(at) is not int or not 0 <= now - at <= 60:
            continue
        if not isinstance(ready, dict) or set(ready) != set(SITES):
            continue
        if any(type(value) is not bool for value in ready.values()):
            continue
        yield report


def select(reports: Mapping, now: int) -> str | None:
    """Require two distinct regional witnesses with complete, fresh observations."""
    votes = dict.fromkeys(SITES, 0)
    for report in fresh_reports(reports, now):
        for site in SITES:
            votes[site] += report['ready'][site]
    return next((site for site in SITES if votes[site] >= 2), None)


def render(site: str) -> str:
    """Return one scoped dnsmasq record with an explicit pilot TTL."""
    return f'local=/{NAME}/\nhost-record={NAME},{SITES[site]},15\n'


def main() -> int:
    """Accept a local shadow snapshot, not remote identity assertions."""
    reports = json.load(sys.stdin)
    if not isinstance(reports, dict):
        raise ValueError('Expected observations indexed by witness')
    site = select(reports, int(time.time()))
    if site is None:
        print('No fresh quorum; do not replace the previous record', file=sys.stderr)
        return 2
    sys.stdout.write(render(site))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
