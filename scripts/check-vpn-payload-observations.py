"""Offline gate for operator-supplied VPN payload observations (not live proof).

Input JSON: profiles lists all versioned Moscow transit listeners as
{id: "<transport>-<port>", transport: "tcp" or "udp"}.
This checks listener coverage, not private client identity coverage.
Both before and after contain one observation per profile: profile, transport,
via_vpn=true, payload_sent_bytes, payload_received_bytes, response_verified=true.
Use sanitized profile labels, never credentials or payload contents. Handshake
success alone is deliberately insufficient. No clients or network calls are run.
"""

import argparse
import json
from pathlib import Path

PAYLOAD_FIELDS = ("payload_sent_bytes", "payload_received_bytes")


def reviewed_profiles() -> dict[str, str]:
    """Return the required listener labels from the versioned transit config."""
    path = Path(__file__).resolve().parents[1] / "deploy/vpn-hardening/moscow-transit.json"
    config = json.loads(path.read_text())
    expected: dict[str, str] = {}
    for inbound in config["inbounds"]:
        transport = inbound["settings"]["allowedNetwork"]
        if transport not in ("tcp", "udp"):
            msg = "unsupported reviewed transport"
            raise ValueError(msg)
        for port in str(inbound["port"]).split(","):
            expected[f"{transport}-{int(port)}"] = transport
    if not expected:
        msg = "empty reviewed inventory"
        raise ValueError(msg)
    return expected


def mapping(payload: object) -> dict[str, object]:
    """Narrow a JSON object or refuse with the gate's TypeError contract."""
    if not isinstance(payload, dict):
        reject = f"expected an object, got {type(payload).__name__}"
        raise TypeError(reject)
    return payload


def check_profiles(entries: object) -> dict[str, str]:
    """Return the declared profile-to-transport map or raise ValueError."""
    if not isinstance(entries, list):
        reject = f"expected a profile array, got {type(entries).__name__}"
        raise TypeError(reject)
    expected: dict[str, str] = {}
    for profile in entries:
        row = mapping(profile)
        name, transport = row.get("id"), row.get("transport")
        if not isinstance(name, str) or not name.strip() or name in expected:
            msg = "invalid or duplicate profile id"
            raise ValueError(msg)
        if transport not in ("tcp", "udp"):
            msg = "invalid transport"
            raise ValueError(msg)
        expected[name] = transport
    return expected


def check_observation(row: object, phase: str, expected: dict[str, str], seen: set[str]) -> None:
    """Validate one observation row against the reviewed inventory."""
    observation = mapping(row)
    name = observation.get("profile")
    if not isinstance(name, str) or name not in expected or name in seen:
        msg = f"{phase}: unknown or duplicate profile"
        raise ValueError(msg)
    seen.add(name)
    if observation.get("transport") != expected[name]:
        msg = f"{phase}: transport mismatch"
        raise ValueError(msg)
    if observation.get("via_vpn") is not True or observation.get("response_verified") is not True:
        msg = f"{phase}: verified VPN payload required"
        raise ValueError(msg)
    for field in PAYLOAD_FIELDS:
        value = observation.get(field)
        if type(value) is not int or value <= 0:
            msg = f"{phase}: positive payload byte counts required"
            raise ValueError(msg)


def check_phase_rows(phase: str, rows: object, expected: dict[str, str]) -> None:
    """Validate one phase's observation list for completeness and content."""
    if not isinstance(rows, list) or len(rows) != len(expected):
        msg = f"{phase}: incomplete observations"
        raise ValueError(msg)
    seen: set[str] = set()
    for row in rows:
        check_observation(row, phase, expected, seen)


def validate(document: object) -> None:
    """Return acceptance only for complete, matched payload observations."""
    data = mapping(document)
    profiles = data.get("profiles")
    if not isinstance(profiles, list) or not profiles:
        msg = "profiles must be nonempty"
        raise ValueError(msg)
    expected = check_profiles(profiles)
    if expected != reviewed_profiles():
        msg = "profiles must match reviewed transit listener inventory"
        raise ValueError(msg)
    for phase in ("before", "after"):
        check_phase_rows(phase, data.get(phase), expected)


def main() -> None:
    """Run the offline observation gate against one JSON document."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("observations", type=Path)
    args = parser.parse_args()
    try:
        validate(json.loads(args.observations.read_text()))
    except (OSError, TypeError, ValueError) as error:
        parser.exit(1, f"BLOCKED: {error}\n")
    print("PASS: supplied before/after payload observations; not independent live verification")


if __name__ == "__main__":
    main()
