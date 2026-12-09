"""Offline synthetic first-canary decision aid; never an authorization or publisher.

Input is a JSON object with rehearsal, git, adoption and actual_outage records.
Each record requires status='pass' and a nonempty evidence reference. References
are opaque labels, never opened. Synthetic success cannot establish live readiness.
"""

import argparse
import json
from pathlib import Path

GATES = ("rehearsal", "git", "adoption", "actual_outage")


def build_report(data: object) -> "dict[str, object]":
    """Keep evidence classes independent and fail closed on incomplete input."""
    if not isinstance(data, dict) or data.get("synthetic") is not True:
        message = "Only explicitly synthetic inputs are accepted"
        raise ValueError(message)
    gates: dict[str, str] = {}
    for name in GATES:
        record = data.get(name)
        valid = (
            isinstance(record, dict)
            and record.get("status") == "pass"
            and isinstance(record.get("evidence"), str)
            and bool(record["evidence"].strip())
        )
        gates[name] = "pass" if valid else "blocked"
    return {
        "scope": "synthetic-offline-only",
        "decision": "rehearsal-only" if all(v == "pass" for v in gates.values()) else "no-go",
        "no_go_reasons": [
            "Synthetic evidence cannot establish live readiness or authorize rollout",
            *[
                name + ": requires pass status and a nonempty evidence reference"
                for name, status in gates.items()
                if status == "blocked"
            ],
        ],
        "gates": gates,
        "publication_authorized": False,
        "live_readiness_established": False,
    }


def main() -> int:
    """Print one synthetic decision report and always exit fail-closed.

    Even when the rehearsal passes, exit code 1 fails closed for
    shell callers.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    args = parser.parse_args()
    try:
        report = build_report(json.loads(args.input.read_text()))
    except (ValueError, OSError) as error:
        parser.error(str(error))
    print(json.dumps(report, sort_keys=True))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
