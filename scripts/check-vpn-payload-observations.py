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


def reviewed_profiles():
    """Required listener labels from versioned config, not private identities."""
    path = Path(__file__).resolve().parents[1] / "deploy/vpn-hardening/moscow-transit.json"
    config = json.loads(path.read_text())
    expected = {}
    for inbound in config["inbounds"]:
        transport = inbound["settings"]["allowedNetwork"]
        if transport not in ("tcp", "udp"):
            raise ValueError("unsupported reviewed transport")
        for port in str(inbound["port"]).split(","):
            expected[f"{transport}-{int(port)}"] = transport
    if not expected:
        raise ValueError("empty reviewed inventory")
    return expected


def validate(document):
    """Return acceptance only for complete, matched payload observations."""
    if not isinstance(document, dict):
        raise ValueError("expected an object")
    profiles = document.get("profiles")
    if not isinstance(profiles, list) or not profiles:
        raise ValueError("profiles must be nonempty")
    expected = {}
    for profile in profiles:
        if not isinstance(profile, dict):
            raise ValueError("invalid profile")
        name, transport = profile.get("id"), profile.get("transport")
        if not isinstance(name, str) or not name.strip() or name in expected:
            raise ValueError("invalid or duplicate profile id")
        if transport not in ("tcp", "udp"):
            raise ValueError("invalid transport")
        expected[name] = transport
    if expected != reviewed_profiles():
        raise ValueError("profiles must match reviewed transit listener inventory")
    for phase in ("before", "after"):
        rows = document.get(phase)
        if not isinstance(rows, list) or len(rows) != len(expected):
            raise ValueError(f"{phase}: incomplete observations")
        seen = set()
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError(f"{phase}: invalid observation")
            name = row.get("profile")
            if not isinstance(name, str) or name not in expected or name in seen:
                raise ValueError(f"{phase}: unknown or duplicate profile")
            seen.add(name)
            if row.get("transport") != expected[name]:
                raise ValueError(f"{phase}: transport mismatch")
            if row.get("via_vpn") is not True or row.get("response_verified") is not True:
                raise ValueError(f"{phase}: verified VPN payload required")
            for field in ("payload_sent_bytes", "payload_received_bytes"):
                value = row.get(field)
                if type(value) is not int or value <= 0:
                    raise ValueError(f"{phase}: positive payload byte counts required")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("observations", type=Path)
    args = parser.parse_args()
    try:
        validate(json.loads(args.observations.read_text()))
    except (OSError, ValueError) as error:
        parser.exit(1, f"BLOCKED: {error}\n")
    print("PASS: supplied before/after payload observations; not independent live verification")


if __name__ == "__main__":
    main()
