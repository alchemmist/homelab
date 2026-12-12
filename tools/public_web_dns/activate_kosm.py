#!/usr/bin/env -S uv run --locked python
"""Activate the merged Kosm pilot on Socrat and verify public DNS and HTTPS."""

import argparse
import getpass
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import cast

import yaml

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ci.quality.public_advertised_routes import check
from tools.public_web_dns.round import KOSM_CANARY, KOSM_SUFFIX_CANARY, ROOT, SITES
from tools.public_web_dns.verify import matches

WRITERS = {
    "socrat-0": SITES["home"],
    "socrat-1": SITES["home"],
    "socrat-2": SITES["nl"],
    "socrat-4": SITES["moscow"],
}
CHALLENGE = "_acme-challenge.apps.socrat.alchemmist.xyz"
WRITER_INVENTORY = ROOT / "ansible/inventory/group_vars/public_zone_writers.yml"
PARENT = "alchemmist.xyz"
SOA_RECOVERY_ATTEMPTS = 10
SOA_RECOVERY_WAIT_SECONDS = 2
DNS_AGREEMENT_ATTEMPTS = 6
DNS_AGREEMENT_WAIT_SECONDS = 3
WILDCARD_HTTPS_ATTEMPTS = 30
WILDCARD_HTTPS_WAIT_SECONDS = 5
HTTPS_READY_CODE = "204"


def run(*args: str, capture: bool = False, ansible_env: dict[str, str] | None = None) -> str:
    """Run one checked command in the appropriate checkout directory."""
    return subprocess.run(
        args,
        cwd=ROOT / "ansible" if ansible_env is not None else ROOT,
        env=ansible_env,
        check=True,
        text=True,
        stdout=subprocess.PIPE if capture else None,
    ).stdout


def kubectl(*args: str, capture: bool = False, namespace: str = "kosm-test") -> str:
    """Read or wait for objects with the operator's configured context."""
    return run("kubectl", "-n", namespace, *args, capture=capture)


def dig_args(
    address: str, host: str, rrtype: str, transport: str, port: int = 53
) -> tuple[str, ...]:
    """Build the same bounded DNS query for local and remote checks."""
    return (
        "dig",
        "@" + address,
        "-p",
        str(port),
        host,
        rrtype,
        transport,
        "+norecurse",
        "+time=2",
        "+tries=1",
        "+noall",
        "+comments",
        "+answer",
    )


def query(address: str, host: str, rrtype: str, transport: str) -> str:
    """Return one DNS response with its flags and answers."""
    result = subprocess.run(
        dig_args(address, host, rrtype, transport),
        text=True,
        capture_output=True,
        timeout=5,
        check=False,
    )
    return result.stdout if result.returncode == 0 else ""


def remote_soa(
    node: str,
    address: str,
    host: str,
    transport: str,
    ansible_env: dict[str, str],
    port: int = 53,
) -> None:
    """Check a DNS path from the writer itself."""
    try:
        with tempfile.TemporaryDirectory() as results:
            run(
                "ansible",
                node,
                "--tree",
                results,
                "-m",
                "ansible.builtin.command",
                "-a",
                shlex.join(dig_args(address, host, "SOA", transport, port)),
                ansible_env=ansible_env,
            )
            result = json.loads((Path(results) / node).read_text()).get("stdout", "")
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        msg = f"{node}: DNS probe failed for {host} at {address}:{port} over {transport}"
        raise RuntimeError(msg) from error
    if not has_soa(result, host):
        msg = f"{node}: no authoritative SOA for {host} at {address}:{port} over {transport}"
        raise RuntimeError(msg)


def has_soa(text: str, host: str) -> bool:
    """Require a positive authoritative SOA for the queried name."""
    return (
        "status: NOERROR," in text
        and any(
            line.startswith(";; flags:") and "aa" in line.split(";")[2].split()
            for line in text.splitlines()
        )
        and any(
            line.split()[:1] == [host + "."] and line.split()[3:4] == ["SOA"]
            for line in text.splitlines()
        )
    )


def configure_challenge(ansible_env: dict[str, str], inventory: dict[str, object]) -> None:
    """Advance one authority only after its upstream and current DNS answer.

    Either HOME node may hold the shared address, so the challenge is
    checked after both members have the new Corefile.
    """
    for node, address in WRITERS.items():
        print(f"Configure the ACME challenge on {node}", flush=True)
        for transport in ("+notcp", "+tcp"):
            if not has_soa(query(address, PARENT, "SOA", transport), PARENT):
                msg = f"Existing DNS at {address} failed its preflight over {transport}"
                raise RuntimeError(msg)
            remote_soa(
                node,
                cast("str", inventory["public_dns_kosm_challenge_service_ip"]),
                CHALLENGE,
                transport,
                ansible_env,
            )

        run(
            "ansible-playbook",
            "playbooks/public-coredns-prepare.yml",
            "--limit",
            node,
            ansible_env=ansible_env,
        )
        run(
            "ansible",
            node,
            "-b",
            "-m",
            "ansible.builtin.systemd_service",
            "-a",
            "name=public-coredns.service state=restarted daemon_reload=true",
            ansible_env=ansible_env,
        )
        zones = (PARENT,) if node == "socrat-0" else (CHALLENGE, PARENT)
        for attempt in range(SOA_RECOVERY_ATTEMPTS):
            if all(
                has_soa(query(address, host, "SOA", transport), host)
                for host in zones
                for transport in ("+notcp", "+tcp")
            ):
                break
            if attempt < SOA_RECOVERY_ATTEMPTS - 1:
                time.sleep(SOA_RECOVERY_WAIT_SECONDS)
        else:
            msg = f"{node}: challenge or parent DNS did not recover at {address}"
            raise RuntimeError(msg)

        if node == "socrat-2":
            for host in (CHALLENGE, PARENT):
                for transport in ("+notcp", "+tcp"):
                    remote_soa(
                        node,
                        cast("str", inventory["public_dns_nl_transit_address"]),
                        host,
                        transport,
                        ansible_env,
                        port=cast("int", inventory["public_dns_nl_transit_port"]),
                    )


def publish_wildcard(ansible_env: dict[str, str]) -> None:
    """Publish the complete selector decision before refreshing any writer."""
    run(
        "ansible-playbook",
        "playbooks/public-web-priority.yml",
        "--tags",
        "selector",
        ansible_env=ansible_env,
    )
    for node, address in WRITERS.items():
        print(f"Apply wildcard publication on {node}", flush=True)
        run(
            "ansible-playbook",
            "playbooks/public-authoritative-dns.yml",
            "--limit",
            node,
            ansible_env=ansible_env,
        )
        run(
            "ansible-playbook",
            "playbooks/public-web-priority.yml",
            "--tags",
            "writers",
            "--limit",
            node,
            ansible_env=ansible_env,
        )

        for transport in ("+notcp", "+tcp"):
            if not has_soa(query(address, PARENT, "SOA", transport), PARENT):
                msg = f"{node}: parent DNS failed after the writer refresh"
                raise RuntimeError(msg)


def verify_wildcard() -> None:
    """Require the same wildcard destination on all authorities and public HTTPS."""
    hosts = (KOSM_CANARY, "kosm-rollout-probe.apps.socrat.alchemmist.xyz")
    for attempt in range(DNS_AGREEMENT_ATTEMPTS):
        answers = [
            (host, query(authority, host, "A", transport))
            for authority in SITES.values()
            for host in hosts
            for transport in ("+notcp", "+tcp")
        ]
        if any(
            all(matches(answer, host, target) for host, answer in answers)
            for target in SITES.values()
        ):
            break
        if attempt < DNS_AGREEMENT_ATTEMPTS - 1:
            time.sleep(DNS_AGREEMENT_WAIT_SECONDS)
    else:
        msg = "The public DNS authorities did not agree on the Kosm wildcard"
        raise RuntimeError(msg)

    for attempt in range(WILDCARD_HTTPS_ATTEMPTS):
        result = subprocess.run(
            (
                "curl",
                "-fsS",
                "--noproxy",
                "*",
                "--max-time",
                "5",
                "-o",
                "/dev/null",
                "-w",
                "%{http_code}",
                f"https://{KOSM_CANARY}/healthz",
            ),
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0 and result.stdout == HTTPS_READY_CODE:
            return
        if attempt < WILDCARD_HTTPS_ATTEMPTS - 1:
            time.sleep(WILDCARD_HTTPS_WAIT_SECONDS)
    msg = "Authoritative DNS is ready, but public HTTPS has not returned HTTP 204"
    raise RuntimeError(msg)


def activate(ansible_env: dict[str, str]) -> None:
    """Apply the activation in order and stop before publication on a failed check."""
    source = kubectl(
        "get",
        "application",
        "kosm",
        "-o",
        "jsonpath={.spec.source.path}",
        capture=True,
        namespace="argocd",
    )
    if source != "deploy/kosm-active":
        msg = "Argo CD has not selected deploy/kosm-active for Kosm"
        raise RuntimeError(msg)
    for secret in ("kosm-acme-update", "kosm-harbor-build", "kosm-harbor-pull"):
        kubectl("get", "secret", secret, "-o", "name")
    for deployment in ("kosm-acme-dns", "kosm-api", "kosm-buildkit"):
        kubectl("rollout", "status", f"deployment/{deployment}", "--timeout=5m")

    inventory = yaml.safe_load(WRITER_INVENTORY.read_text())
    service_ip = kubectl(
        "get",
        "service",
        "kosm-acme-dns",
        "-o",
        "jsonpath={.spec.clusterIP}",
        capture=True,
    )
    live_ip = cast("str", inventory["public_dns_kosm_challenge_service_ip"])
    if service_ip != live_ip:
        msg = "The live Kosm ACME Service IP differs from the DNS writer inventory"
        raise RuntimeError(msg)
    configure_challenge(ansible_env, inventory)
    kubectl(
        "wait",
        "certificate/kosm-wildcard-tls",
        "--for=condition=Ready",
        "--timeout=10m",
    )

    for site, address in SITES.items():
        for host in (KOSM_CANARY, KOSM_SUFFIX_CANARY):
            verdict = check(host, address)
            if verdict != "matched":
                msg = f"{site}: {host} failed HTTPS admission: {verdict}"
                raise RuntimeError(msg)

    publish_wildcard(ansible_env)
    verify_wildcard()


def main() -> int:
    """Use the operator's existing credentials and ask for sudo once if requested."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--ask-become-pass", action="store_true", help="prompt once for Ansible sudo"
    )
    args = parser.parse_args()
    ansible_env = dict(os.environ)
    if args.ask_become_pass:
        ansible_env["ANSIBLE_BECOME_PASS"] = getpass.getpass("Ansible sudo password: ")
    try:
        activate(ansible_env)
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"Kosm activation stopped: {error}", file=sys.stderr)
        return 1
    print(f"https://{KOSM_CANARY}/healthz returned 204. Kosm is ready for login and deploy.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
