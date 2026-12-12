"""List every public route's single-IP acceptance cases or check one client's DNS view."""

import argparse
import socket

import yaml

from ci.quality.closed_root_backend import view
from ci.quality.public_web import CATALOG

EVIDENCE_FIELDS = ("endpoint_evidence", "isolation_evidence", "dns_evidence")
ENTRIES = {
    name: item["publicIP"] for name, item in yaml.safe_load(CATALOG.read_text())["replicas"].items()
}


def cases(catalog: dict[str, object]) -> dict[tuple[str, str, str], str]:
    """Retain namespace/path owners; policy and topology gaps are not passing tests."""
    rows: dict[tuple[str, str, str], str] = {}
    hosts = view(catalog["hosts"])
    replicas = view(catalog["replicas"])
    for ns, host_map in hosts.items():
        for host, raw_policy in view(host_map).items():
            policy = view(raw_policy)
            for entry in replicas:
                if policy.get("route") == "reserved":
                    state = "reserved"
                elif policy.get("route") == "vpn-transit":
                    state = "dedicated VPN path"
                elif policy.get("route") == "fixed-relay":
                    state = "fixed relay"
                elif policy.get("dns") == "external":
                    state = "external DNS; not a self-IP case"
                else:
                    state = "unverified"
                rows[ns, host, entry] = state
    return rows


def endpoint_coverage(
    catalog: dict[str, object],
    results: dict[tuple[str, str, str], bool],
    survivor_evidence: list[dict[str, object]] | None = None,
) -> dict[tuple[str, str], dict[str, object]]:
    """Summarize supplied fixed-IP results offline, never infer outage evidence.

    Results are exact namespace/name/entrance cases, not DNS or isolation proof.
    Missing cases and truthy non-booleans cannot count as endpoint success.
    References are opaque offline provenance, not authenticated observations.
    No observations are collected and no catalog classification is changed.
    """
    matrix = cases(catalog)
    records = {}
    duplicates = set()
    if survivor_evidence is None:
        survivor_evidence = []
    for record in survivor_evidence:
        if not all(
            isinstance(record.get(k), str) and record[k] for k in ("namespace", "host", "site")
        ):
            message = "invalid survivor identity"
            raise ValueError(message)
        key = (record.get("namespace"), record.get("host"), record.get("site"))
        if key in records:
            duplicates.add(key)
        records[key] = record
    output = {}
    for ns, host in sorted({(ns, host) for ns, host, _ in matrix}):
        eligible = all(
            state == "unverified"
            for (namespace, name, _), state in matrix.items()
            if (namespace, name) == (ns, host)
        )
        entries = view(catalog["replicas"])

        def proven(entry: str, *, namespace: str, hostname: str, ok: bool) -> bool:
            key = (namespace, hostname, entry)
            record = records.get(key, {})
            refs = [
                record.get(name)
                for name in ("endpoint_evidence", "isolation_evidence", "dns_evidence")
            ]
            return (
                ok
                and key not in duplicates
                and results.get(key) is True
                and record.get("status") == "pass"
                and all(isinstance(ref, str) and ref.strip() for ref in refs)
                and len(set(refs)) == len(EVIDENCE_FIELDS)
            )

        output[ns, host] = {
            "sole_survivor_acceptance": bool(entries)
            and all(proven(e, namespace=ns, hostname=host, ok=eligible) for e in entries),
            "all_fixed_ip_endpoints_pass": eligible
            and bool(entries)
            and all(results.get((ns, host, entry)) is True for entry in entries),
            "sole_survivor_evidence": {
                entry: (
                    "evidenced"
                    if proven(entry, namespace=ns, hostname=host, ok=eligible)
                    else "unverified"
                )
                if eligible
                else matrix[ns, host, entry]
                for entry in entries
            },
        }
    return output


def dns_view(host: str) -> set[str]:
    """Use the client's ordinary address selection inputs, including any IPv6 answers."""
    return {str(item[4][0]) for item in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}


def main() -> int:
    """By default print an offline matrix; perform DNS lookup only on explicit request."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dns", nargs=3, metavar=("NAMESPACE", "HOST", "SURVIVOR"))
    args = parser.parse_args()
    rows = cases(yaml.safe_load(CATALOG.read_text()))
    if not args.dns:
        print("namespace\thost\thome only\tnl only\tmoscow only")
        for ns, host in sorted({(ns, host) for ns, host, _ in rows}):
            print("\t".join([ns, host, *(rows[ns, host, entry] for entry in ENTRIES)]))
        return 0
    ns, host, entry = args.dns
    if entry not in ENTRIES:
        parser.error(f"Unknown survivor {entry!r}; choose from {', '.join(ENTRIES)}")
    state = rows.get((ns, host, entry))
    if state is None:
        parser.error(f"Unknown matrix case: {ns}/{host} at {entry}")
    if state != "unverified":
        parser.error(
            f"Matrix case is not eligible for a DNS check: {state} ({ns}/{host} at {entry})"
        )
    try:
        actual = dns_view(host)
    except OSError as exc:
        print(f"DNS check failed: {type(exc).__name__}")
        return 1
    if actual != {ENTRIES[entry]}:
        print(f"DNS does not resolve exclusively to {entry}: {', '.join(sorted(actual))}")
        return 1
    print(f"Client DNS matches {entry}; TLS, application and outage independence are unverified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
