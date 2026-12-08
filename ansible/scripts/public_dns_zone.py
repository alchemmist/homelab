#!/usr/bin/env python3
"""Render the alchemmist.xyz zone from static records and ingress health."""

import argparse
import os
import socket
import subprocess
from pathlib import Path

HOME = "109.173.40.247"
VPS = "109.120.141.60"
MOSCOW = "91.189.82.238"
TTL = 60
MOSCOW_CANARY = "ingress-canary-moscow"

# Names that currently publish both public entrances and can follow health.
FAILOVER = [
    "@",
    "www",
    "2.socrat",
    "3.socrat",
    "argocd.socrat",
    "auth.socrat",
    "bot.socrat",
    "cats",
    "chat",
    "fq",
    "grafana-mcp.socrat",
    "grafana.socrat",
    "harbor.socrat",
    "img",
    "kuma.socrat",
    "litellm.socrat",
    "llm",
    "llm.socrat",
    "lms",
    "monori",
    "n8n.socrat",
    "netbird.socrat",
    "openhands.socrat",
    "pr-agent.socrat",
    "rancher.socrat",
    "remark42",
    "rustfs.socrat",
    "search.socrat",
    "socrat",
    "spi-evidence.socrat",
    "spi.socrat",
    "sso.socrat",
    "status",
    "umami",
    "venice.socrat",
    "wiki.socrat",
    "wishlist",
]

# Systemd may opt in an exact, comma-separated cohort only after wire admission.
# Identical renderer on every authority; the operator cannot supply arbitrary IPs.
SELF_IP_BY_NODE = {
    "socrat-0": HOME,
    "socrat-1": HOME,
    "socrat-2": VPS,
    "socrat-4": MOSCOW,
}
# Never publish this new owner via the legacy health/failover policy.
SELF_IP_ONLY = {"sync.socrat"}
SELF_IP_OWNERS = (frozenset(FAILOVER) - {"2.socrat", "3.socrat", "sso.socrat"}) | SELF_IP_ONLY

KOSM_WILDCARD = "*.apps.socrat"


def managed_web_owners(cohort):
    """Validate managed owner names without introducing self-IP fallbacks."""
    owners = cohort.split(",") if cohort else []
    allowed = SELF_IP_OWNERS | {KOSM_WILDCARD}
    if len(set(owners)) != len(owners) or not set(owners) <= allowed:
        raise ValueError("Invalid unmanaged/duplicate public web owner")
    return owners


def local_web_answers(cohort, node):
    """Default/unset is the original publisher, including Monori's regional policy."""
    owners = managed_web_owners(cohort)
    if not owners:
        return None
    if node not in SELF_IP_BY_NODE:
        raise ValueError("Invalid public web authority")
    return dict.fromkeys((owner for owner in owners if owner != KOSM_WILDCARD), SELF_IP_BY_NODE[node])


# Names that have a single published address and must not move.
STATIC_A = {
    "pg.socrat": [HOME],
    "mariadb.socrat": [HOME],
    "redis.socrat": [HOME],
    "vpn": ["91.189.82.238"],
    "netbird-relay-vps.socrat": [VPS],
    "devsyringe": [HOME],
    "mail": [HOME],
    "rooms": [HOME],
    "sync": [HOME],
    "sync-0": [HOME],
    "sync-1": [HOME],
}

TXT = [
    "google-site-verification=TEJ0Yt1fy0WpksDJwAjEiNlsHQjVbdYUlEWfsAYxlRk",
    "v=spf1 mx ~all",
    "yandex-verification: 44929ed931452fe4",
]


def healthy_addresses(home_up, vps_up):
    """Execute healthy_addresses."""
    chosen = []
    if home_up:
        chosen.append(HOME)
    if vps_up:
        chosen.append(VPS)
    if not chosen:
        return [HOME, VPS]
    return chosen


def monori_addresses(home_ok, moscow_ok):
    """Never publish the regionally blocked NL entrance, including on probe failure."""
    return [ip for ip, ok in ((HOME, home_ok), (MOSCOW, moscow_ok)) if ok] or [
        HOME,
        MOSCOW,
    ]


def monori_https(address, port, timeout):
    """Bound the entire verified HTTPS exchange, including slow response headers."""
    host = "monori.alchemmist.xyz"
    try:
        result = subprocess.run(
            [
                "curl",
                "--disable",
                "--noproxy",
                "*",
                "--silent",
                "--max-time",
                str(timeout),
                "--resolve",
                f"{host}:{port}:{address}",
                "--output",
                "/dev/null",
                "--write-out",
                "%{http_code}",
                f"https://{host}:{port}/",
            ],
            capture_output=True,
            text=True,
            timeout=timeout + 0.5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and result.stdout == "200"


def render(
    serial,
    home_up,
    vps_up,
    *,
    monori_health=None,
    web_answers=None,
    moscow_canary=False,
    private_gui_dns01=False,
):
    """Execute render."""
    addresses = healthy_addresses(home_up, vps_up)
    lines = [
        "$ORIGIN alchemmist.xyz.",
        "$TTL %d" % TTL,
        "@ IN SOA ns1.alchemmist.xyz. hostmaster.alchemmist.xyz. (%d 60 30 604800 60)"
        % serial,
        "@ IN NS ns1.alchemmist.xyz.",
        "@ IN NS ns2.alchemmist.xyz.",
        "@ IN NS ns3.alchemmist.xyz.",
        f"ns1 IN A {HOME}",
        f"ns2 IN A {VPS}",
        "ns3 IN A 91.189.82.238",
        "@ IN MX 10 mail.alchemmist.xyz.",
    ]
    if private_gui_dns01:
        lines.append("sync-validation IN NS ns3.alchemmist.xyz.")
        for node in (0, 1):
            lines.append(
                f"_acme-challenge.{node}.socrat IN CNAME "
                f"node{node}.sync-validation.alchemmist.xyz."
            )
    for value in TXT:
        lines.append(f'@ IN TXT "{value}"')
    for name in FAILOVER:
        if web_answers and name in web_answers:
            continue
        # Preserve the existing production LMS/OIDC primary/standby policy.
        selected = [HOME] if home_up and name in {"lms", "auth.socrat"} else addresses
        if name == "monori":
            selected = monori_addresses(
                *(monori_health if monori_health is not None else (home_up, True))
            )
        for address in selected:
            lines.append(f"{name} IN A {address}")
    for name in sorted(STATIC_A):
        for address in STATIC_A[name]:
            lines.append(f"{name} IN A {address}")
    for name, address in sorted((web_answers or {}).items()):
        if name in STATIC_A:
            msg = "Web record conflicts with fixed infrastructure record"
            raise ValueError(msg)
        lines.append(f"{name} IN A {address}")
    if moscow_canary:
        # A disposable HTTP-01 owner, never a member of the health-driven set.
        if any(
            fields[0].lower() == MOSCOW_CANARY
            for row in lines
            if len(fields := row.split()) >= 3 and fields[1] == "IN"
        ):
            msg = "Canary owner already exists"
            raise ValueError(msg)
        lines.append(f"{MOSCOW_CANARY} IN A {MOSCOW}")
    lines.append("")
    return "\n".join(lines)


def probe(address, port, timeout) -> bool | None:
    """Execute probe."""
    sock = socket.socket()
    sock.settimeout(timeout)
    try:
        sock.connect((address, port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def main() -> None:
    """Execute main."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--serial", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--home-target", default=HOME)
    parser.add_argument("--vps-target", default=VPS)
    parser.add_argument(
        "--assume-moscow", choices=("probe", "up", "down"), default="probe"
    )
    parser.add_argument("--port", type=int, default=443)
    parser.add_argument("--timeout", type=float, default=3)
    parser.add_argument(
        "--assume-home", choices=("probe", "up", "down"), default="probe"
    )
    parser.add_argument(
        "--assume-vps", choices=("probe", "up", "down"), default="probe"
    )
    parser.add_argument(
        "--moscow-canary",
        action="store_true",
        help="Include only the fixed disposable Moscow HTTP-01 canary A record",
    )
    parser.add_argument("--private-gui-dns01", action="store_true")
    args = parser.parse_args()
    cohort = os.environ.get("PUBLIC_DNS_SELF_IP_OWNERS", "")
    owners = managed_web_owners(cohort)
    overrides = local_web_answers(cohort, socket.gethostname())
    selection = os.environ.get("PUBLIC_DNS_WISHLIST_SITE")
    if selection is not None:
        if not overrides or "wishlist" not in overrides:
            raise ValueError("Wishlist must belong to the managed cohort")
        overrides["wishlist"] = {"home": HOME, "moscow": MOSCOW, "nl": VPS}[selection]
    if owners and Path("/var/lib/public-web-priority/enabled").is_file():
        from public_web_priority_fetch import answers

        overrides = answers(overrides or {}, owners)
    home_up = (
        True
        if args.assume_home == "up"
        else False
        if args.assume_home == "down"
        else probe(args.home_target, args.port, args.timeout)
    )
    vps_up = (
        True
        if args.assume_vps == "up"
        else False
        if args.assume_vps == "down"
        else probe(args.vps_target, args.port, args.timeout)
    )

    # Explicit assume flags keep offline acceptance deterministic.
    def checked(mode, up, target):
        return up and (mode != "probe" or monori_https(target, args.port, args.timeout))

    monori_health = (
        checked(args.assume_home, home_up, args.home_target),
        checked(args.assume_moscow, args.assume_moscow != "down", MOSCOW),
    )
    text = render(
        args.serial,
        home_up,
        vps_up,
        monori_health=monori_health,
        web_answers=overrides,
        moscow_canary=args.moscow_canary,
        private_gui_dns01=args.private_gui_dns01,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    previous = args.output.read_text() if args.output.exists() else ""
    if previous != text:
        temporary = args.output.with_suffix(".zone.tmp")
        temporary.write_text(text)
        temporary.replace(args.output)
        print(f"updated home={home_up} vps={vps_up}")
    else:
        print(f"unchanged home={home_up} vps={vps_up}")


if __name__ == "__main__":
    main()
