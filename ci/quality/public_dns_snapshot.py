"""Read the public DNS wire view at the three inventory addresses; never publish.

Exit zero only for one shared inventory A and empty authoritative AAAA on every checked
ordinary name. A matching answer does not identify the process behind the IP,
verify delegation, change an owner's policy or prove TLS or outage independence.
"""

import ipaddress
import json
import re
import subprocess
import sys
from collections.abc import Collection, Mapping
from concurrent.futures import ThreadPoolExecutor

import yaml

from ci.quality import common
from ci.quality.public_web_catalog import CATALOG, ZONE

MAX_NAME_LENGTH = 253
ANSWER_ROW_FIELDS = 5
SOA_ROW_FIELDS = 11
NODATA_TAIL_ROWS = 2
EXPECTED_SITES = {"home", "nl", "moscow"}
LABEL = "[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"


OBJ = dict[str, object]


def questions(catalog: object) -> list[str]:
    """Return the sorted managed web names, refusing anything outside the zone."""
    shape = "catalog is not the reviewed inventory"
    if not isinstance(catalog, dict):
        raise TypeError(shape)
    web_hosts: list[object] = []
    if not isinstance(catalog.get("hosts"), dict):
        raise TypeError(shape)
    for per_site in catalog["hosts"].values():
        if not isinstance(per_site, dict):
            raise TypeError(shape)
        for host, policy in per_site.items():
            if not isinstance(policy, dict):
                raise TypeError(shape)
            if policy.get("dns") == "managed" and policy.get("route", "web") == "web":
                web_hosts.append(host)
    names = sorted({str(h) for h in web_hosts})
    reason = "unexpected managed DNS name"
    if not names or any(
        (n != ZONE and not n.endswith("." + ZONE))
        or len(n) > MAX_NAME_LENGTH
        or not all(re.fullmatch(LABEL, part) for part in n.split("."))
        for n in names
    ):
        raise ValueError(reason)
    return names


def addresses(text: str, host: str, kind: str) -> list[str]:
    """Accept only a complete, authoritative, nonrecursive address RRset or NODATA.

    No EDNS/DO: only the single reviewed SOA is accepted; DNSSEC
    denial records require a separately reviewed verifier, not
    skipped rows. This is an observer for the reviewed public zone,
    not a generic DNS validator: it pins the SOA identity but not the
    changing serial or timer values.
    """
    match = _header_flags(text)
    section = _question_section(text, host, kind)
    count = int(match[2])
    tail = section[1:]
    missing_answer = "missing answer section"
    if count and tail[:1] != [";; ANSWER SECTION:"]:
        raise ValueError(missing_answer)
    if count == 0:
        return _nodata_authority(host, match[3], tail)
    unexpected_authority = "unexpected authority section on positive answer"
    if match[3] != "0":
        raise ValueError(unexpected_authority)
    rr = [line.split() for line in tail[1:]]
    count_mismatch = "answer count mismatch"
    if len(rr) != count:
        raise ValueError(count_mismatch)
    return _sorted_unique_answers(host, kind, count, rr)


def _header_flags(text: str) -> "re.Match[str]":
    """Return the flags match of one complete strictly-authoritative NOERROR reply."""
    lines = text.strip().splitlines()
    headers = [s for s in lines if s.startswith(";; ->>HEADER<<-")]
    flags = [s for s in lines if s.startswith(";; flags:")]
    incomplete = "no complete NOERROR reply"
    if (
        len(headers) != 1
        or not re.fullmatch(r";; ->>HEADER<<- opcode: QUERY, status: NOERROR, id: \d+", headers[0])
        or len(flags) != 1
    ):
        raise ValueError(incomplete)
    match = re.fullmatch(
        r";; flags: ([^;]+); QUERY: 1, ANSWER: (\d+), AUTHORITY: (\d+), ADDITIONAL: 0", flags[0]
    )
    nonauthoritative = "not strictly authoritative"
    if not match or set(match[1].split()) != {"qr", "aa"}:
        raise ValueError(nonauthoritative)
    return match


def _question_section(text: str, host: str, kind: str) -> list[str]:
    """Return the non-empty tail after the single reviewed question entry."""
    lines = text.strip().splitlines()
    unexpected = "unexpected question section"
    if kind not in {"A", "AAAA"} or lines.count(";; QUESTION SECTION:") != 1:
        raise ValueError(unexpected)
    section = [line for line in lines[lines.index(";; QUESTION SECTION:") + 1 :] if line]
    mismatch = "question mismatch"
    if not section or section[0].split() != [";" + host + ".", "IN", kind]:
        raise ValueError(mismatch)
    return section


def _nodata_authority(host: str, authority: str, tail: list[str]) -> list[str]:
    """Accept exactly one reviewed-zone SOA as the NODATA authority proof."""
    missing_soa = "invalid NODATA authority proof"
    if not (host.lower() == ZONE or host.lower().endswith("." + ZONE)):
        raise ValueError(missing_soa)
    if authority != "1" or len(tail) != NODATA_TAIL_ROWS or tail[0] != ";; AUTHORITY SECTION:":
        raise ValueError(missing_soa)
    soa = tail[1].split()
    if (
        len(soa) != SOA_ROW_FIELDS
        or soa[0].lower() != ZONE + "."
        or soa[2:4] != ["IN", "SOA"]
        or [n.lower() for n in soa[4:6]] != ["ns1." + ZONE + ".", "hostmaster." + ZONE + "."]
        or not re.fullmatch(r"[0-9]{1,10}", soa[1])
        or int(soa[1]) >= 2**31
        or not all(re.fullmatch(r"[0-9]{1,10}", n) and int(n) < 2**32 for n in soa[6:])
    ):
        raise ValueError(missing_soa)
    return []


def _sorted_unique_answers(host: str, kind: str, count: int, rr: list[list[str]]) -> list[str]:
    """Parse the reviewed direct-address RRset rows into one unique sorted answer."""
    result = []
    indirect = "non-address or indirect answer"
    for row in rr:
        if (
            len(row) != ANSWER_ROW_FIELDS
            or row[0] != host + "."
            or not row[1].isdecimal()
            or row[2:4] != ["IN", kind]
        ):
            raise ValueError(indirect)
        result.append(
            str((ipaddress.IPv4Address if kind == "A" else ipaddress.IPv6Address)(row[4]))
        )
    duplicate = "duplicate answer"
    if len(set(result)) != count:
        raise ValueError(duplicate)
    return sorted(result)


def observe(
    site: str, ip: str, names: list[str]
) -> tuple[str, dict[str, dict[str, list[str] | None]]]:
    """Query one authority replica for every managed name over UDP and TCP.

    Dig output, exception text or an unreviewed address is never
    logged; rejected replies surface only as their reason code.
    """
    rows: dict[str, dict[str, list[str] | None]] = {}
    for host in names:
        for proto in ("udp", "tcp"):
            results: dict[str, list[str] | None] = {}
            for kind in ("A", "AAAA"):
                try:
                    reply = common.command(
                        [
                            "dig",
                            "@" + ip,
                            "+tcp" if proto == "tcp" else "+notcp",
                            "+ignore",
                            "+tries=1",
                            "+time=2",
                            "+noedns",
                            "+norecurse",
                            "+noall",
                            "+comments",
                            "+question",
                            "+answer",
                            "+authority",
                            host + ".",
                            kind,
                        ],
                        timeout=4,
                    )
                    results[kind] = addresses(reply.stdout, host, kind)
                except (ValueError, RuntimeError, subprocess.SubprocessError, OSError) as exc:
                    results[kind] = None
                    if isinstance(exc, ValueError):
                        reason = "reply-rejected"
                    elif isinstance(exc, subprocess.TimeoutExpired):
                        reason = "observer-deadline"
                    elif (
                        isinstance(exc, RuntimeError)
                        and str(exc) == "dig failed (exit 9); no fallback"
                    ):
                        reason = "dig-no-reply"
                    else:
                        reason = "observer-error"
                    print(f"dns-wire-miss {site} {host} {proto} {kind} {reason}", file=sys.stderr)
            rows[host + "/" + proto] = results
    return site, rows


def agreed_answer(
    row: Mapping[str, list[str] | None],
    reference: Mapping[str, list[str] | None] | None,
    allowed: Collection[str],
) -> bool:
    """Accept only the same single reviewed A and no AAAA across wire samples."""
    return row == reference and any(row == {"A": [ip], "AAAA": []} for ip in allowed)


def main() -> int:
    """Report the three replicas' wire views and exit non-zero on any drift.

    Coverage is checked as well as values: an empty or partial sample
    is not success.
    """
    catalog = yaml.safe_load(CATALOG.read_text())
    names = questions(catalog)
    ips = {s: str(ipaddress.IPv4Address(i["publicIP"])) for s, i in catalog["replicas"].items()}
    reason = "unexpected authority inventory"
    if set(ips) != EXPECTED_SITES or len(set(ips.values())) != len(EXPECTED_SITES):
        raise ValueError(reason)
    with ThreadPoolExecutor(len(EXPECTED_SITES)) as pool:
        report = dict(pool.map(lambda site: observe(site, ips[site], names), ips))
    print(json.dumps(report, sort_keys=True))
    expected_keys = {host + "/" + proto for host in names for proto in ("udp", "tcp")}
    return int(
        set(report) != set(ips)
        or any(
            set(report[site]) != expected_keys
            or any(
                not agreed_answer(
                    row, report["home"].get(key.rsplit("/", 1)[0] + "/udp"), ips.values()
                )
                for key, row in report[site].items()
            )
            for site in ips
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
