"""Check private self-IP DNS using dig inside an existing, explicitly approved probe Pod."""

import argparse
import ipaddress
import json
import re
import subprocess

import yaml

from ci.quality import common
from ci.quality.public_web import CATALOG, ZONE

NAMESPACE = "public-dns-rehearsal"
RR_FIELDS = 5
NODATA_LINES = 6
SOA_FIELDS = 11


def check_reply(output: str, names: list[str], address: str) -> None:
    """Check the question, authoritative status and complete answer of every response."""
    prefix, *blocks = re.split(
        r"^(?:;; Got answer:\n)?;; ->>HEADER<<- ", output, flags=re.MULTILINE
    )
    if prefix.strip() or not names or len(blocks) != len(names):
        reason = "incomplete dig batch"
        raise ValueError(reason)
    for name, block in zip(names, blocks, strict=True):
        flags = re.search(r"^;; flags: ([^;]*);", block, re.MULTILINE)
        not_authoritative = f"{name}: not a complete authoritative response"
        if (
            "status: NOERROR," not in block.splitlines()[0]
            or not flags
            or not {"qr", "aa"} <= set(flags[1].split())
            or {"tc", "ra"}.intersection(flags[1].split())
        ):
            raise ValueError(not_authoritative)
        _, qmark, rest = block.partition(";; QUESTION SECTION:")
        qtext, amark, atext = rest.partition(";; ANSWER SECTION:")
        missing_sections = f"{name}: missing question or answer section"
        if (
            not qmark
            or not amark
            or block.count(";; QUESTION SECTION:") != 1
            or block.count(";; ANSWER SECTION:") != 1
            or any(
                line.startswith(";") and not line.startswith(";;") for line in atext.splitlines()
            )
        ):
            raise ValueError(missing_sections)
        question = [
            line[1:].split()
            for line in qtext.splitlines()
            if line.startswith(";") and not line.startswith(";;")
        ]
        answers = [
            line.split() for line in atext.splitlines() if line.strip() and not line.startswith(";")
        ]
        unexpected_shape = f"{name}: unexpected question or answer count"
        if question != [[name + ".", "IN", "A"]] or len(answers) != 1:
            raise ValueError(unexpected_shape)
        answer = answers[0]
        not_replica_address = f"{name}: answer does not equal the replica address"
        if (
            len(answer) != RR_FIELDS
            or answer[0] != name + "."
            or not answer[1].isdigit()
            or answer[2:] != ["IN", "A", address]
        ):
            raise ValueError(not_replica_address)


def check_empty_aaaa(output: str, names: list[str]) -> None:
    """Require one complete authoritative NODATA response per existing name, not silence.

    Expect a "Got answer" prefix line: dig -f may prefix
    each reply with its own.
    """
    prefix, *blocks = re.split(
        r"^(?:;; Got answer:\n)?;; ->>HEADER<<- ", output, flags=re.MULTILINE
    )
    if prefix.strip() or not names or len(blocks) != len(names):
        reason = "incomplete AAAA batch"
        raise ValueError(reason)
    for name, block in zip(names, blocks, strict=True):
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if len(lines) != NODATA_LINES or not re.fullmatch(
            r"opcode: QUERY, status: NOERROR, id: [0-9]+", lines[0]
        ):
            reason = "invalid AAAA response frame"
            raise ValueError(reason)
        flags = re.fullmatch(
            r";; flags: (qr aa|aa qr); QUERY: 1, ANSWER: 0, AUTHORITY: 1, ADDITIONAL: 0", lines[1]
        )
        if (
            not flags
            or lines[2] != ";; QUESTION SECTION:"
            or lines[3].split() != [";" + name + ".", "IN", "AAAA"]
            or lines[4] != ";; AUTHORITY SECTION:"
        ):
            reason = "invalid AAAA question or counts"
            raise ValueError(reason)
        soa = lines[5].split()
        if (
            len(soa) != SOA_FIELDS
            or soa[0] != ZONE + "."
            or soa[2:6] != ["IN", "SOA", "ns1." + ZONE + ".", "hostmaster." + ZONE + "."]
            or not re.fullmatch(r"[0-9]{1,10}", soa[1])
            or int(soa[1]) >= 2**31
            or not all(re.fullmatch(r"[0-9]{1,10}", n) and int(n) < 2**32 for n in soa[6:])
        ):
            reason = "invalid AAAA authority SOA"
            raise ValueError(reason)


KUBE = ["kubectl", "--context=Socrat", "--namespace", NAMESPACE]


def main() -> int:
    """Probe every site/transport pair through the approved Pod; exit non-zero on drift.

    Type errors are reported bare by name: never print dig
    bodies and never mistake an incomplete batch for success.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "pod", help="existing tokenless DNS probe Pod in the private rehearsal namespace"
    )
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", args.pod):
        parser.error("invalid Pod name")
    catalog = yaml.safe_load(CATALOG.read_text())
    names = sorted(
        {
            host
            for hosts in catalog["hosts"].values()
            for host, policy in hosts.items()
            if policy.get("route", "web") == "web" and policy["dns"] == "managed"
        }
    )
    if not names:
        reason = "empty managed host catalog"
        raise ValueError(reason)
    failures = 0
    for label, entry in catalog["replicas"].items():
        for transport in ("udp", "tcp"):
            try:
                check_case(args.pod, label, entry, names, transport)
            except (
                subprocess.SubprocessError,
                ValueError,
                KeyError,
                RuntimeError,
                TypeError,
            ) as exc:
                print(f"{label} {transport}: not verified ({type(exc).__name__})", flush=True)
                failures += 1
            else:
                print(
                    f"{label} {transport}: {len(names)} authoritative self-IP A "
                    f"and {len(names)} AAAA NODATA",
                    flush=True,
                )
    return int(failures != 0)


def check_case(
    pod: str, label: str, entry: dict[str, object], names: list[str], transport: str
) -> None:
    """Run one dig batch inside the approved Pod and verify its answers."""
    if transport not in {"udp", "tcp"}:
        message = "unsupported DNS transport"
        raise ValueError(message)
    svc = json.loads(
        common.command(
            [*KUBE, "get", "service", f"authority-{label}-probe", "-o", "json"], timeout=15
        ).stdout
    )["spec"]
    ip = ipaddress.ip_address(svc["clusterIP"])
    expected_ports = {
        (f"dns-{protocol.lower()}", protocol, 53, 1053) for protocol in ("UDP", "TCP")
    }
    unexpected_service = "unexpected authority Service contract"
    if (
        svc.get("selector") != {"app.kubernetes.io/instance": "authority-" + label}
        or {
            (p.get("name"), p.get("protocol"), p.get("port"), p.get("targetPort"))
            for p in svc["ports"]
        }
        != expected_ports
    ):
        raise ValueError(unexpected_service)
    not_private_service = f"{label}: not a private rehearsal Service"
    if svc["type"] != "ClusterIP" or ip not in ipaddress.ip_network("10.43.0.0/16"):
        raise ValueError(not_private_service)
    public_ip = entry.get("publicIP")
    no_replica_address = f"{label}: replica entry has no public IP"
    if not isinstance(public_ip, str):
        raise TypeError(no_replica_address)
    cmd = [
        *KUBE,
        "exec",
        "-i",
        pod,
        "--",
        "dig",
        "@" + str(ip),
        "+tcp" if transport == "tcp" else "+notcp",
        "+ignore",
        "+tries=1",
        "+time=2",
        "+noedns",
        "+norecurse",
        "+noall",
        "+nocmd",
        "+comments",
        "+question",
        "+answer",
        "-f",
        "/dev/stdin",
    ]
    result = common.command(
        cmd,
        stdin="".join(f"{name}. A\n" for name in names),
        timeout=30,
    )
    check_reply(result.stdout, names, str(ipaddress.IPv4Address(public_ip)))
    result = common.command(
        [*cmd[:-2], "+authority", *cmd[-2:]],
        stdin="".join(f"{name}. AAAA\n" for name in names),
        timeout=30,
    )
    check_empty_aaaa(result.stdout, names)


if __name__ == "__main__":
    raise SystemExit(main())
