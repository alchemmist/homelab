#!/usr/bin/env python3
"""Render the alchemmist.xyz zone from static records and ingress health.

FAILOVER names currently publish both public entrances and can follow health.
SELF_IP_ONLY owners may serve via the self-IP policy but are never published
through the legacy health/failover policy. STATIC_A names have a single
published address and must not move.
"""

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

SELF_IP_BY_NODE = {
    "socrat-0": HOME,
    "socrat-1": HOME,
    "socrat-2": VPS,
    "socrat-4": MOSCOW,
}
SELF_IP_ONLY = {"sync.socrat"}
SELF_IP_OWNERS = (frozenset(FAILOVER) - {"2.socrat", "3.socrat", "sso.socrat"}) | SELF_IP_ONLY

KOSM_WILDCARD = "*.kosm.socrat"


def managed_web_owners(cohort: str) -> "list[str]":
    """Validate managed owner names without introducing self-IP fallbacks.

    The admitted cohort is the published self-IP owner set plus the
    reviewed Kosm wildcard and only that set; duplicate names are refused
    with the unchanged unmanaged/duplicate refusal.
    """
    owners = cohort.split(",") if cohort else []
    allowed = SELF_IP_OWNERS | {KOSM_WILDCARD}
    if len(set(owners)) != len(owners) or not set(owners) <= allowed:
        msg = "Invalid unmanaged/duplicate public web owner"
        raise ValueError(msg)
    return owners


def local_web_answers(cohort: str, node: str) -> "dict[str, str] | None":
    """Map an admitted self-IP cohort to this authority's published addresses.

    Systemd may opt in an exact, comma-separated cohort only after wire
    admission; the identical renderer runs on every authority, and the
    operator cannot supply arbitrary IPs. Default/unset means the original
    publisher, including Monori's regional policy. The Kosm wildcard is
    admitted by the cohort validation but never published via the legacy
    self-IP authority set.
    """
    owners = managed_web_owners(cohort)
    if not owners:
        return None
    if node not in SELF_IP_BY_NODE:
        msg = "Invalid public web authority"
        raise ValueError(msg)
    published = (owner for owner in owners if owner != KOSM_WILDCARD)
    return dict.fromkeys(published, SELF_IP_BY_NODE[node])


STATIC_A = {
    "dev.monori": [HOME],
    "prestable.monori": [HOME],
    "pg.socrat": [HOME],
    "mariadb.socrat": [HOME],
    "redis.socrat": [HOME],
    "compute.socrat": [HOME],
    "rabbitmq.common.socrat": [HOME],
    "rabbitmq.critical.socrat": [HOME],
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


def healthy_addresses(*, home_up: bool, vps_up: bool) -> "list[str]":
    """Collect the currently reachable entrances, or both when none answer."""
    chosen = [address for address, up in ((HOME, home_up), (VPS, vps_up)) if up]
    return chosen or [HOME, VPS]


def monori_addresses(*, home_ok: bool, moscow_ok: bool) -> "list[str]":
    """Never publish the regionally blocked NL entrance, including on probe failure.

    An empty result falls back to home and Moscow so the record never
    disappears entirely.
    """
    return [ip for ip, ok in ((HOME, home_ok), (MOSCOW, moscow_ok)) if ok] or [
        HOME,
        MOSCOW,
    ]


def monori_https(address: str, port: int, timeout: float) -> bool:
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


MIN_ZONE_LINE_FIELDS = 3


def render(
    serial: int,
    home_up: bool,
    vps_up: bool,
    *,
    monori_health: "tuple[bool, bool] | None" = None,
    web_answers: "dict[str, str] | None" = None,
    moscow_canary: bool = False,
    private_gui_dns01: bool = False,
) -> str:
    """Assemble the zone under one reviewed record sequence.

    Each later record family reuses the placement policy established by the
    earlier lines, preserves the existing production LMS/OIDC
    primary/standby policy, and the disposable Moscow canary is a fixed
    HTTP-01 owner that is never a member of the health-driven set.
    """
    addresses = healthy_addresses(home_up=home_up, vps_up=vps_up)
    lines = [
        "$ORIGIN alchemmist.xyz.",
        f"$TTL {TTL}",
        f"@ IN SOA ns1.alchemmist.xyz. hostmaster.alchemmist.xyz. ({serial} 60 30 604800 60)",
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
        lines.extend(
            f"_acme-challenge.{node}.socrat IN CNAME node{node}.sync-validation.alchemmist.xyz."
            for node in (0, 1)
        )
    lines.extend(f'@ IN TXT "{value}"' for value in TXT)
    for name in FAILOVER:
        if web_answers and name in web_answers:
            continue
        selected = [HOME] if home_up and name in {"lms", "auth.socrat"} else addresses
        if name == "monori":
            monori_home, monori_moscow = (
                monori_health if monori_health is not None else (home_up, True)
            )
            selected = monori_addresses(home_ok=monori_home, moscow_ok=monori_moscow)
        lines.extend(f"{name} IN A {address}" for address in selected)
    lines.extend(
        f"{name} IN A {address}" for name in sorted(STATIC_A) for address in STATIC_A[name]
    )
    web_records = sorted((web_answers or {}).items())
    for name, _ in web_records:
        if name in STATIC_A:
            msg = "Web record conflicts with fixed infrastructure record"
            raise ValueError(msg)
    lines.extend(f"{name} IN A {address}" for name, address in web_records)
    if moscow_canary:
        if any(
            fields[0].lower() == MOSCOW_CANARY
            for row in lines
            if len(fields := row.split()) >= MIN_ZONE_LINE_FIELDS and fields[1] == "IN"
        ):
            msg = "Canary owner already exists"
            raise ValueError(msg)
        lines.append(f"{MOSCOW_CANARY} IN A {MOSCOW}")
    lines.append("")
    return "\n".join(lines)


def probe(address: str, port: int, timeout: float) -> bool:
    """Attempt one TCP connect and report reachability."""
    sock = socket.socket()
    sock.settimeout(timeout)
    try:
        sock.connect((address, port))
    except OSError:
        return False
    else:
        return True
    finally:
        sock.close()


def main() -> None:
    """Render the zone file from CLI arguments and probe inputs, then publish it."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--serial", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--home-target", default=HOME)
    parser.add_argument("--vps-target", default=VPS)
    parser.add_argument("--assume-moscow", choices=("probe", "up", "down"), default="probe")
    parser.add_argument("--port", type=int, default=443)
    parser.add_argument("--timeout", type=float, default=3)
    parser.add_argument("--assume-home", choices=("probe", "up", "down"), default="probe")
    parser.add_argument("--assume-vps", choices=("probe", "up", "down"), default="probe")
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
            msg = "Wishlist must belong to the managed cohort"
            raise ValueError(msg)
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

    def checked(mode: str, *, up: bool, target: str) -> bool:
        """Resolve Monori health, keeping offline acceptance deterministic.

        Explicit assume flags bypass the network probe so acceptance runs do
        not depend on a live Monori entrance.
        """
        return up and (mode != "probe" or monori_https(target, args.port, args.timeout))

    monori_health = (
        checked(args.assume_home, up=home_up, target=args.home_target),
        checked(args.assume_moscow, up=args.assume_moscow != "down", target=MOSCOW),
    )
    text = render(
        args.serial,
        home_up=home_up,
        vps_up=vps_up,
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
