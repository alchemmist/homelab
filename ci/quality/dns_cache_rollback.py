"""Offline cache-overlap gate; consumes evidence, never probes or changes DNS.

JSON input: old/new map hostnames to nonempty destination lists; checks contains
host, destination, observed_at (epoch seconds), reachable (boolean), and reference
(an operator evidence identifier). Every destination in the union needs fresh
positive evidence, covering every committed replica IP. TTL expiry alone never
satisfies this gate. Results only cover the supplied inventory-managed names
and observation window, not authorization to activate changes.
"""

import argparse
import json
import math
from pathlib import Path
from typing import NamedTuple

import yaml


class EvidenceWindow(NamedTuple):
    """The observation instant and the maximum evidence age in seconds."""

    now: float
    max_age: float


def validate(data: object, *, now: float, max_age: float = 300) -> list[str]:
    """Return blocking reasons for an explicitly scoped rollback evidence bundle."""
    errors: list[str] = []
    if not math.isfinite(now) or not math.isfinite(max_age) or max_age <= 0:
        invalid_window = "Invalid evidence window"
        raise ValueError(invalid_window)
    if not isinstance(data, dict):
        return ["Evidence must be an object"]
    inventory = yaml.safe_load(
        (Path(__file__).resolve().parents[2] / "deploy/public-web/entrances.yaml").read_text()
    )
    managed = {
        host
        for group in inventory["hosts"].values()
        for host, config in group.items()
        if config.get("dns") == "managed"
    }
    destinations = {replica["publicIP"] for replica in inventory["replicas"].values()}
    old, new = data.get("old"), data.get("new")
    if not isinstance(old, dict) or not old or not isinstance(new, dict) or set(old) != set(new):
        return ["Old and new destination maps must cover the same nonempty host scope"]
    if not set(old) <= managed:
        return ["Host scope must contain only inventory-managed public DNS names"]
    checks = data.get("checks", [])
    if not isinstance(checks, list):
        return ["Checks must be a list"]
    expected = {
        (host, destination)
        for host in old
        for items in (old[host], new[host])
        if isinstance(items, list)
        for destination in items
        if isinstance(destination, str)
    }
    if any(
        not isinstance(c, dict)
        or not isinstance(c.get("host"), str)
        or not isinstance(c.get("destination"), str)
        or (c.get("host"), c.get("destination")) not in expected
        for c in checks
    ):
        return ["Checks contain evidence outside the declared host/destination scope"]
    window = EvidenceWindow(now, max_age)
    for host in old:
        errors.extend(host_errors(host, (old[host], new[host]), checks, destinations, window))
    return errors


def host_errors(
    host: object,
    lists: "tuple[object, object]",
    checks: "list[object]",
    destinations: "set[str]",
    window: EvidenceWindow,
) -> list[str]:
    """Return the blocking reasons for one host pair of destination lists."""
    errors: list[str] = []
    if not isinstance(host, str) or not host:
        errors.append("Invalid host or destination list")
        return errors
    for raw_items in lists:
        if not isinstance(raw_items, list) or not raw_items:
            errors.append("Invalid host or destination list")
            return errors
        items: list[object] = raw_items
        for item in items:
            if not isinstance(item, str) or not item.strip():
                errors.append("Invalid host or destination list")
                return errors
    old_raw, new_raw = lists
    if not isinstance(old_raw, list) or not isinstance(new_raw, list):
        errors.append("Invalid host or destination list")
        return errors
    old_list = [item for item in old_raw if isinstance(item, str)]
    new_list = [item for item in new_raw if isinstance(item, str)]
    if set(old_list + new_list) != destinations:
        errors.append(f"Destination union must cover inventory replicas: {host}")
    for destination in sorted(set(old_list + new_list)):
        error = destination_error(host, destination, checks, window)
        if error is not None:
            errors.append(error)
    return errors


def destination_error(
    host: str,
    destination: str,
    checks: "list[object]",
    window: EvidenceWindow,
) -> str | None:
    """Return the blocking message for one unfresh or ambiguous destination.

    Ambiguous duplicate evidence fails closed rather than hiding
    a failure.
    """
    matching = [
        c
        for c in checks
        if isinstance(c, dict) and c.get("host") == host and c.get("destination") == destination
    ]
    valid = len(matching) == 1
    if valid and isinstance(matching[0], dict):
        c = matching[0]
        stamp = c.get("observed_at")
        if (
            isinstance(stamp, bool)
            or not isinstance(stamp, (int, float))
            or not math.isfinite(stamp)
        ):
            valid = False
        else:
            reference = c.get("reference")
            valid = (
                0 <= window.now - stamp <= window.max_age
                and c.get("reachable") is True
                and isinstance(reference, str)
                and bool(reference.strip())
            )
    if not valid:
        return f"Missing unambiguous fresh reachability evidence: {host} -> {destination}"
    return None


def main() -> int:
    """Validate the evidence file given on the command line."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--now", type=float, required=True)
    parser.add_argument("--max-age", type=float, default=300)
    args = parser.parse_args()
    errors: list[str]
    try:
        data = json.loads(args.evidence.read_text())
    except (OSError, ValueError) as exc:
        errors = [str(exc)]
    else:
        if isinstance(data, dict):
            errors = validate(data, now=args.now, max_age=args.max_age)
        else:
            evidence_not_object = "Evidence must be an object"
            errors = [evidence_not_object]
    print(json.dumps({"passed": not errors, "errors": errors}))
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
