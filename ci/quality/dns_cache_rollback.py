"""Offline cache-overlap gate; consumes evidence, never probes or changes DNS.

JSON input: old/new map hostnames to nonempty destination lists; checks contains
host, destination, observed_at (epoch seconds), reachable (boolean), and reference
(an operator evidence identifier). Every destination in the union needs fresh
positive evidence, covering every committed replica IP. TTL expiry alone never satisfies this gate. Results only cover
the supplied inventory-managed names and observation window, not authorization to activate changes.
"""
import argparse
import json
import math

import yaml
from pathlib import Path


def validate(data, *, now, max_age=300):
    """Return blocking reasons for an explicitly scoped rollback evidence bundle."""
    errors = []
    if not math.isfinite(now) or not math.isfinite(max_age) or max_age <= 0:
        raise ValueError("Invalid evidence window")
    if not isinstance(data, dict):
        return ["Evidence must be an object"]
    inventory = yaml.safe_load((Path(__file__).resolve().parents[2] /
                                "deploy/public-web/entrances.yaml").read_text())
    managed = {host for group in inventory["hosts"].values()
               for host, config in group.items() if config.get("dns") == "managed"}
    destinations = {replica["publicIP"] for replica in inventory["replicas"].values()}
    old, new = data.get("old"), data.get("new")
    if not isinstance(old, dict) or not old or not isinstance(new, dict) or set(old) != set(new):
        return ["Old and new destination maps must cover the same nonempty host scope"]
    if not set(old) <= managed:
        return ["Host scope must contain only inventory-managed public DNS names"]
    checks = data.get("checks", [])
    if not isinstance(checks, list):
        return ["Checks must be a list"]
    expected = {(host, destination) for host in old
                for items in (old[host], new[host]) if isinstance(items, list)
                for destination in items if isinstance(destination, str)}
    if any(not isinstance(c, dict) or
           not isinstance(c.get("host"), str) or
           not isinstance(c.get("destination"), str) or
           (c.get("host"), c.get("destination")) not in expected for c in checks):
        return ["Checks contain evidence outside the declared host/destination scope"]
    for host in old:
        lists = (old[host], new[host])
        if not isinstance(host, str) or not host or any(
            not isinstance(items, list) or not items or any(
                not isinstance(item, str) or not item.strip() for item in items
            ) for items in lists
        ):
            errors.append("Invalid host or destination list")
            continue
        if set(old[host] + new[host]) != destinations:
            errors.append(f"Destination union must cover inventory replicas: {host}")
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
