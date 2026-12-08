#!/usr/bin/env python3
"""Render the alchemmist.xyz zone from static records and ingress health.

FAILOVER lists the names that currently publish both public entrances
and can follow health. SELF_IP_BY_NODE is the renderer-shared mapping
(Identical renderer on every authority; the operator cannot supply
arbitrary IPs) for the exact, comma-separated cohort Systemd may opt in
only after wire admission. SELF_IP_ONLY owners (sync.socrat) are never
published via the legacy health/failover policy. STATIC_A names have a
single published address and must not move. Existing LMS/OIDC
primary/standby policy is preserved, the moscow canary owner stays a
disposable HTTP-01 identity outside the health-driven set, and the
explicit assume flags keep offline acceptance deterministic.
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


def local_web_answers(cohort: str, node: str) -> "dict[str, str] | None":
    """Default/unset is the original publisher, including Monori's regional policy."""
    if not cohort:
        return None
    owners = cohort.split(",")
    if (
        node not in SELF_IP_BY_NODE
        or len(set(owners)) != len(owners)
        or not set(owners) <= SELF_IP_OWNERS
    ):
        raise ValueError("Invalid authority or unmanaged/duplicate self-IP owner")
    return dict.fromkeys(owners, SELF_IP_BY_NODE[node])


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


def healthy_addresses(*, home_up: bool, vps_up: bool) -> "list[str]":
    """Execute healthy_addresses."""
    chosen = []
    if home_up:
        chosen.append(HOME)
    if vps_up:
        chosen.append(VPS)
    if not chosen:
        return [HOME, VPS]
    return chosen


def monori_addresses(*, home_ok: bool, moscow_ok: bool) -> "list[str]":
    """Never publish the regionally blocked NL entrance, including on probe failure."""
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


def render(
    serial: int,
    *,
    home_up: bool,
    vps_up: bool,
    monori_health: "tuple[bool, bool] | None" = None,
    web_answers: "dict[str, str] | None" = None,
    moscow_canary: bool = False,
) -> str:
    """Execute render.

    The existing production LMS/OIDC primary/standby policy is
    preserved. The moscow canary is a disposable HTTP-01 owner, never a
    member of the health-driven set.
    """
    addresses = healthy_addresses(home_up=home_up, vps_up=vps_up)
    lines = [
        "$ORIGIN alchemmist.xyz.",
        "$TTL %d" % TTL,
        "@ IN SOA ns1.alchemmist.xyz. hostmaster.alchemmist.xyz. (%d 60 30 604800 60)" % serial,
        "@ IN NS ns1.alchemmist.xyz.",
        "@ IN NS ns2.alchemmist.xyz.",
        "@ IN NS ns3.alchemmist.xyz.",
        f"ns1 IN A {HOME}",
        f"ns2 IN A {VPS}",
        "ns3 IN A 91.189.82.238",
        "@ IN MX 10 mail.alchemmist.xyz.",
    ]
    for value in TXT:
        lines.append(f'@ IN TXT "{value}"')
    for name in FAILOVER:
        if web_answers and name in web_answers:
            continue
        selected = [HOME] if home_up and name in {"lms", "auth.socrat"} else addresses
        if name == "monori":
            home_ok, moscow_ok = monori_health if monori_health is not None else (home_up, True)
            selected = monori_addresses(home_ok=home_ok, moscow_ok=moscow_ok)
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


def probe(address: str, port: int, timeout: float) -> bool:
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
    """Execute main.

    The explicit assume flags keep offline acceptance deterministic.
    """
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
    args = parser.parse_args()
    overrides = local_web_answers(
        os.environ.get("PUBLIC_DNS_SELF_IP_OWNERS", ""), socket.gethostname()
    )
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

    def checked(*, mode: str, up: bool, target: str) -> bool:
        return up and (mode != "probe" or monori_https(target, args.port, args.timeout))

    monori_health = (
        checked(mode=args.assume_home, up=home_up, target=args.home_target),
        checked(mode=args.assume_moscow, up=args.assume_moscow != "down", target=MOSCOW),
    )
    text = render(
        args.serial,
        home_up=home_up,
        vps_up=vps_up,
        monori_health=monori_health,
        web_answers=overrides,
        moscow_canary=args.moscow_canary,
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
