"""Compare a decision snapshot with every managed A RRset at each public authority."""

import argparse
import ipaddress
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

SITES = {"home": "109.173.40.247", "moscow": "91.189.82.238", "nl": "109.120.141.60"}
ANSWER_TOKENS = 5


def matches(text: str, host: str, address: str) -> bool:
    """Require an authoritative success with exactly the expected answer."""
    lines = text.splitlines()
    records = [line.split() for line in lines if line and not line.startswith(";")]
    return (
        any("status: NOERROR," in line for line in lines)
        and any(
            line.startswith(";; flags:") and "aa" in line.split(";", 3)[2].split() for line in lines
        )
        and len(records) == 1
        and len(records[0]) == ANSWER_TOKENS
        and records[0][0].lower() == host + "."
        and records[0][2:] == ["IN", "A", address]
    )


def main() -> int:
    """Diff the decision snapshot on stdin against live answers at every authority."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("owners", nargs="+")
    args = parser.parse_args()
    decision = json.load(sys.stdin)
    if set(decision) != set(args.owners) or not all(v in SITES for v in decision.values()):
        message = "Decision does not cover the expected managed cohort"
        raise ValueError(message)

    def verify(case: "tuple[str, str]") -> "tuple[str, str, bool]":
        """Probe one authority/owner pair and report whether its answer matches."""
        authority, owner = case
        host = "alchemmist.xyz" if owner == "@" else owner + ".alchemmist.xyz"
        out = subprocess.run(
            [
                "dig",
                "@" + str(ipaddress.IPv4Address(authority)),
                "-q",
                host,
                "-t",
                "A",
                "+norecurse",
                "+tries=2",
                "+time=2",
                "+noall",
                "+comments",
                "+answer",
            ],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
        return (
            authority,
            host,
            out.returncode == 0 and matches(out.stdout, host, SITES[decision[owner]]),
        )

    with ThreadPoolExecutor(5) as pool:
        results = list(pool.map(verify, ((ip, o) for ip in SITES.values() for o in decision)))
    for ip, host, ok in results:
        if not ok:
            print(ip, host, "not verified")
    print(f"{sum(ok for _, _, ok in results)}/{len(results)} authoritative answers match")
    return int(any(not ok for _, _, ok in results))


if __name__ == "__main__":
    raise SystemExit(main())
