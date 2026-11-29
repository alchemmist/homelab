"""Offline cache-overlap gate; consumes evidence, never probes or changes DNS.

JSON input: old/new map hostnames to nonempty destination lists; checks contains
host, destination, observed_at (epoch seconds), reachable (boolean), and reference
(an operator evidence identifier). Every destination in the union needs fresh
positive evidence. TTL expiry alone never satisfies this gate. Results only cover
the supplied names and observation window, not authorization to activate changes.
"""
import argparse
import json
import math
from pathlib import Path


def validate(data, *, now, max_age=300):
    """Return blocking reasons for an explicitly scoped rollback evidence bundle."""
    errors = []
    if not math.isfinite(now) or not math.isfinite(max_age) or max_age <= 0:
        raise ValueError("Invalid evidence window")
    old, new = data.get("old"), data.get("new")
    if not isinstance(old, dict) or not old or not isinstance(new, dict) or set(old) != set(new):
        return ["Old and new destination maps must cover the same nonempty host scope"]
    checks = data.get("checks", [])
    if not isinstance(checks, list):
        return ["Checks must be a list"]
    for host in old:
        lists = (old[host], new[host])
        if not isinstance(host, str) or not host or any(
            not isinstance(items, list) or not items or any(
                not isinstance(item, str) or not item.strip() for item in items
            ) for items in lists
        ):
            errors.append("Invalid host or destination list")
            continue
        for destination in sorted(set(old[host] + new[host])):
            matching = [c for c in checks if isinstance(c, dict)
                        and c.get("host") == host and c.get("destination") == destination]
            # Ambiguous duplicate evidence fails closed rather than hiding a failure.
            valid = len(matching) == 1
            if valid:
                c = matching[0]
                stamp = c.get("observed_at")
                valid = (type(stamp) in (int, float) and math.isfinite(stamp)
                         and 0 <= now - stamp <= max_age
                         and c.get("reachable") is True
                         and isinstance(c.get("reference"), str) and bool(c["reference"].strip()))
            if not valid:
                errors.append(f"Missing unambiguous fresh reachability evidence: {host} -> {destination}")
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--now", type=float, required=True)
    parser.add_argument("--max-age", type=float, default=300)
    args = parser.parse_args()
    try:
        data = json.loads(args.evidence.read_text())
        if not isinstance(data, dict):
            raise ValueError("Evidence must be an object")
        errors = validate(data, now=args.now, max_age=args.max_age)
    except (OSError, ValueError) as exc:
        errors = [str(exc)]
    print(json.dumps({"passed": not errors, "errors": errors}))
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
