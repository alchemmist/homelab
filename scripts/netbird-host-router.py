#!/usr/bin/env python3
"""Plan NetBird peers on the existing socrat-0 and socrat-2 hosts.

The default command path only validates and renders files. It does not enroll
peers, talk to management, or change WireGuard, K3s, or OpenSSH.
"""

import argparse
import hashlib
import ipaddress
import json
import re
import sys
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "deploy/netbird/images.lock.json"
TABLE = "netbird_host_router"
IFACE = "nb-host"
FRONTEND_PORT = 8443
GRAFANA = "grafana.socrat.alchemmist.xyz"
UPSTREAM_IP = "10.250.0.3"
UPSTREAM_PORT = 443
SSH_ADDR = "10.250.0.2"
SSH_PORTS = {22, 2222}
IPv4_VERSION = 4
MIN_OVERLAY_PREFIXLEN = 16
MAX_OVERLAY_PREFIXLEN = 24
MIN_CLIENT_MEM_MIB = 32
MIN_FRONTEND_MEM_MIB = 16
DISTINCT_FAILURE_DOMAINS = 2
MAX_COMBINED_MEM_MIB = 128
CLIENT_MEM = "96m"
FRONTEND_MEM = "32m"
HEADROOM_MIB = 256
VPS_OBSERVED_KIB = 455948
OVERLAY_PLACEHOLDER = "__NB_OVERLAY_IP__"
URL_PLACEHOLDER = "__MANAGEMENT_URL__"
FORBIDDEN_IFACES = {
    "wg-socrat",
    "cni0",
    "docker0",
    "eth0",
    "eno1",
    "wlan0",
    "enp2s0",
    "lo",
    "wt0",
}
PROTECTED = [
    "0.0.0.0/8",
    "10.42.0.0/16",
    "10.43.0.0/16",
    "10.250.0.0/24",
    "172.17.0.0/16",
    "172.18.0.0/16",
    "176.98.185.0/24",
    "192.168.0.0/24",
]
HOSTS = ("socrat-0", "socrat-2")
EXECUTABLE_MARKERS = (
    "/etc/wireguard",
    "wg-quick",
    "wg set",
    "wg addconf",
    "authorized_keys",
    "sshd_config",
    "--privileged",
    "--allow-server-ssh=true",
    "0.0.0.0/0",
    "10.42.0.0",
    "10.43.0.0",
    "10.250.0.0/24",
    "docker.sock",
    "/etc/ssh",
    "ip route",
    "ip rule",
)


def require(*, ok: bool, message: str) -> None:
    """Fail with the given message unless the constraint holds."""
    if not ok:
        raise ValueError(message)


def default_facts() -> dict[str, object]:
    """Observed hosts. ssh_probe is a TCP connect, not an OpenSSH login."""
    return {
        "schema_version": 1,
        "overlay_cidr": "100.96.0.0/16",
        "interface": IFACE,
        "frontend_port": FRONTEND_PORT,
        "frontend_name": GRAFANA,
        "upstream_address": UPSTREAM_IP,
        "upstream_port": UPSTREAM_PORT,
        "ssh_address": SSH_ADDR,
        "ssh_port": 2222,
        "ssh_probe": {
            "address": SSH_ADDR,
            "accepted_port": 2222,
            "refused_ports": [22, 2224],
            "method": "tcp-connect",
            "login": False,
        },
        "management_url": None,
        "client_memory": CLIENT_MEM,
        "frontend_memory": FRONTEND_MEM,
        "hosts": [
            {
                "name": "socrat-0",
                "failure_domain": "home-lan",
                "owned": ["10.250.0.1", "192.168.0.23"],
                "public_addresses": [],
                "egress_iface": "wg-socrat",
                "snat_address": "10.250.0.1",
                "routes": ["10.250.0.0/24"],
                "mem_available_kib": 14630540,
                "sudo_nopass": False,
                "runtime": None,
            },
            {
                "name": "socrat-2",
                "failure_domain": "vps-109.120.141.60",
                "owned": ["10.250.0.2", "109.120.141.60"],
                "public_addresses": ["109.120.141.60"],
                "egress_iface": "wg-socrat",
                "snat_address": "10.250.0.2",
                "routes": ["10.250.0.0/24", "192.168.0.23/32", "192.168.0.24/32"],
                "mem_available_kib": VPS_OBSERVED_KIB,
                "sudo_nopass": False,
                "runtime": "docker",
            },
        ],
    }


def parse_mib(value: str | None) -> int:
    """Parse a Kubernetes-style memory limit such as "96m" into MiB."""
    match = re.fullmatch(r"([1-9][0-9]*)m", value or "")
    if match is None:
        msg = "memory limit must look like 96m"
        raise ValueError(msg)
    return int(match.group(1))


def client_image() -> str:
    """Return the verified, digest-pinned NetBird 0.82.0 client image reference."""
    item: dict[str, str] = json.loads(LOCK.read_text())["images"]["client"]
    require(
        ok=item["repository"] == "netbirdio/netbird" and item["tag"] == "0.82.0",
        message="client lock is not the pinned 0.82.0 image",
    )
    require(
        ok=re.fullmatch(r"sha256:[0-9a-f]{64}", item["digest"]) is not None,
        message="client digest invalid",
    )
    return item["repository"] + ":" + item["tag"] + "@" + item["digest"]


def _host_map(facts: dict[str, object]) -> dict[str, dict[str, object]]:
    hosts = facts["hosts"]
    require(
        ok=isinstance(hosts, list) and [h.get("name") for h in hosts] == list(HOSTS),
        message="hosts must be exactly socrat-0 then socrat-2",
    )
    hosts_list = cast("list[dict[str, object]]", hosts)
    return {cast("str", h["name"]): h for h in hosts_list}


def classify(host: dict[str, object], address: object) -> str:
    """Classify an address as input, forward, or unreachable for the host."""
    ip = ipaddress.ip_address(cast("str", address))
    owned = {ipaddress.ip_address(item) for item in cast("list[str]", host["owned"])}
    if ip in owned:
        return "input"
    for route in cast("list[str]", host["routes"]):
        if ip in ipaddress.ip_network(route):
            return "forward"
    return "unreachable"


def validate(facts: dict[str, object]) -> dict[str, object]:
    """Enforce every reviewed invariant on the facts document after freezing."""
    require(ok=isinstance(facts, dict), message="facts must be an object")
    require(
        ok=facts.get("schema_version") == 1,
        message="unsupported schema_version",
    )
    allowed = {
        "schema_version",
        "overlay_cidr",
        "interface",
        "frontend_port",
        "frontend_name",
        "upstream_address",
        "upstream_port",
        "ssh_address",
        "ssh_port",
        "ssh_probe",
        "management_url",
        "client_memory",
        "frontend_memory",
        "hosts",
    }
    require(ok=set(facts) == allowed, message="unexpected or missing fact keys")
    overlay = cast(
        "ipaddress.IPv4Network",
        ipaddress.ip_network(cast("str", facts["overlay_cidr"]), strict=True),
    )
    require(
        ok=overlay.version == IPv4_VERSION
        and overlay.subnet_of(ipaddress.IPv4Network("100.64.0.0/10"))
        and MIN_OVERLAY_PREFIXLEN <= overlay.prefixlen <= MAX_OVERLAY_PREFIXLEN,
        message="overlay must be a CGNAT IPv4 /16 through /24",
    )
    for prefix in PROTECTED:
        require(
            ok=not overlay.overlaps(ipaddress.ip_network(prefix)),
            message="overlay overlaps " + prefix,
        )
    iface = cast("str", facts["interface"])
    require(
        ok=iface == IFACE and re.fullmatch(r"[a-z][a-z0-9-]{0,14}", iface) is not None,
        message="interface must be the dedicated nb-host name",
    )
    require(
        ok=iface not in FORBIDDEN_IFACES and not iface.startswith("wg"),
        message="interface collides with an existing device",
    )
    require(ok=facts["frontend_port"] == FRONTEND_PORT, message="frontend port must stay 8443")
    require(
        ok=facts["frontend_name"] == GRAFANA,
        message="frontend name must be the Grafana hostname",
    )
    require(
        ok=facts["upstream_address"] == UPSTREAM_IP and facts["upstream_port"] == UPSTREAM_PORT,
        message="upstream must stay the verified Grafana listener 10.250.0.3:443",
    )
    require(
        ok=facts["ssh_address"] == SSH_ADDR,
        message="SSH target must stay the existing 10.250.0.2 address",
    )
    require(
        ok=type(facts["ssh_port"]) is int and facts["ssh_port"] in SSH_PORTS,
        message="SSH port must be exactly one of 22 or 2222",
    )
    probe = cast("dict[str, object] | None", facts["ssh_probe"])
    if probe is not None:
        require(
            ok=set(probe) == {"address", "accepted_port", "refused_ports", "method", "login"},
            message="ssh_probe keys invalid",
        )
        require(
            ok=probe["method"] == "tcp-connect" and probe["login"] is False,
            message="ssh_probe must be a non-login TCP connect",
        )
        require(
            ok=probe["address"] == SSH_ADDR and probe["accepted_port"] == facts["ssh_port"],
            message="ssh_port contradicts the TCP probe",
        )
        require(
            ok=isinstance(probe["refused_ports"], list)
            and cast("int", facts["ssh_port"]) not in probe["refused_ports"],
            message="ssh_port was refused by the probe",
        )
        refused = cast("list[object]", probe["refused_ports"])
        require(
            ok=all(type(port) is int for port in refused),
            message="refused ports must be integers",
        )
    url = cast("str | None", facts["management_url"])
    if url is not None:
        require(
            ok=re.fullmatch(r"https://[a-z0-9.-]+(:443)?", url) is not None,
            message="management_url must be https://hostname",
        )
    require(
        ok=parse_mib(cast("str", facts["client_memory"])) >= MIN_CLIENT_MEM_MIB,
        message="client memory cap too small",
    )
    require(
        ok=parse_mib(cast("str", facts["frontend_memory"])) >= MIN_FRONTEND_MEM_MIB,
        message="frontend memory cap too small",
    )
    hosts = _host_map(facts)
    require(
        ok=len({hosts[name]["failure_domain"] for name in HOSTS}) == DISTINCT_FAILURE_DOMAINS,
        message="failure domains must differ",
    )
    for host in hosts.values():
        require(
            ok=set(host)
            == {
                "name",
                "failure_domain",
                "owned",
                "public_addresses",
                "egress_iface",
                "snat_address",
                "routes",
                "mem_available_kib",
                "sudo_nopass",
                "runtime",
            },
            message="host keys invalid",
        )
        require(
            ok=host["egress_iface"] == "wg-socrat",
            message="egress interface is the existing mesh interface",
        )
        require(
            ok=host["runtime"] in {None, "docker", "host"},
            message="runtime must be docker, host, or unknown",
        )
        require(
            ok=type(host["sudo_nopass"]) is bool
            and type(cast("int", host["mem_available_kib"])) is int
            and cast("int", host["mem_available_kib"]) > 0,
            message="host privilege or memory fact invalid",
        )
        owned = cast("list[str]", host["owned"])
        public = cast("list[str]", host["public_addresses"])
        for address in owned + public + [cast("str", host["snat_address"])]:
            ipaddress.ip_address(address)
        for route in cast("list[str]", host["routes"]):
            ipaddress.ip_network(route, strict=False)
    require(
        ok=ipaddress.ip_address(SSH_ADDR)
        in {ipaddress.ip_address(item) for item in cast("list[str]", hosts["socrat-2"]["owned"])},
        message="socrat-2 must own 10.250.0.2; that is what makes SSH INPUT on that host",
    )
    require(
        ok=ipaddress.ip_address(SSH_ADDR)
        not in {
            ipaddress.ip_address(item) for item in cast("list[str]", hosts["socrat-0"]["owned"])
        },
        message="socrat-0 must not own the SSH target",
    )
    require(
        ok=classify(hosts["socrat-2"], SSH_ADDR) == "input",
        message="socrat-2 delivery must be INPUT",
    )
    require(
        ok=classify(hosts["socrat-0"], SSH_ADDR) == "forward",
        message="socrat-0 delivery must be FORWARD",
    )
    routers = [name for name in HOSTS if classify(hosts[name], SSH_ADDR) == "forward"]
    require(
        ok=routers == ["socrat-0"],
        message="SSH has one routing peer; socrat-2 cannot be a second router for its own address",
    )
    validated: dict[str, object] = facts
    return validated


def blockers_for(facts: dict[str, object]) -> tuple[list[str], list[str]]:
    """Return deployment blockers and operator notes derived from the validated facts."""
    facts = validate(facts)
    hosts = _host_map(facts)
    blockers = []
    notes = []
    if facts["management_url"] is None:
        blockers.append("management_url_unpublished")
    for name in HOSTS:
        host = hosts[name]
        if host["sudo_nopass"] is not True:
            blockers.append(name + ": noninteractive sudo unavailable")
        if host["runtime"] is None:
            blockers.append(
                name + ": container runtime not proven (docker info failed on socrat-0)"
            )
    vps = hosts["socrat-2"]
    avail = cast("int", vps["mem_available_kib"]) / 1024
    client_mib = parse_mib(cast("str", facts["client_memory"]))
    frontend_mib = parse_mib(cast("str", facts["frontend_memory"]))
    need = client_mib + frontend_mib
    if vps["mem_available_kib"] == VPS_OBSERVED_KIB:
        notes.append("socrat-2 MemAvailable is 446 MiB (455948 KiB)")
    else:
        vps_kib = cast("int", vps["mem_available_kib"])
        notes.append(f"socrat-2 MemAvailable is {avail:.0f} MiB ({vps_kib} KiB)")
    notes.append(
        f"client cap {facts['client_memory']} plus frontend cap {facts['frontend_memory']}; "
        f"{HEADROOM_MIB} MiB headroom required on the VPS"
    )
    if need > MAX_COMBINED_MEM_MIB or avail < need + HEADROOM_MIB:
        blockers.append(
            f"socrat-2: memory caps do not fit inside 446 MiB with {HEADROOM_MIB} MiB headroom"
        )
    ssh_port = cast("int", facts["ssh_port"])
    notes.append(
        f"SSH {SSH_ADDR}:{ssh_port} is INPUT on socrat-2 and FORWARD only on socrat-0; "
        "route HA is false"
    )
    notes.append(
        f"Grafana listeners are separate overlay destinations on TCP {FRONTEND_PORT}, "
        f"upstream {UPSTREAM_IP}:{UPSTREAM_PORT}"
    )
    return blockers, notes


def bind_allowed(address: object, overlay_cidr: object) -> bool:
    """Return True only for a dedicated, non-loopback address inside the overlay."""
    try:
        addr = ipaddress.ip_address(cast("str", address))
        overlay = ipaddress.ip_network(cast("str", overlay_cidr), strict=True)
    except (TypeError, ValueError):
        return False
    if addr.is_unspecified or addr.is_loopback or addr.is_multicast or addr.is_link_local:
        return False
    if addr not in overlay:
        return False
    return all(addr not in ipaddress.ip_network(prefix) for prefix in PROTECTED)


def roles(facts: dict[str, object]) -> dict[str, dict[str, object]]:
    """Summarize each host's SSH delivery and Grafana roles from validated facts."""
    facts = validate(facts)
    hosts = _host_map(facts)
    return {
        name: {
            "ssh_delivery": classify(hosts[name], facts["ssh_address"]),
            "ssh_routing_peer": classify(hosts[name], facts["ssh_address"]) == "forward",
            "grafana": "overlay-input",
            "disable_server_routes": name == "socrat-2",
        }
        for name in HOSTS
    }


def _nft(host: dict[str, object], facts: dict[str, object]) -> str:
    iface = cast("str", facts["interface"])
    port = cast("int", facts["frontend_port"])
    lines = [
        f"add table ip {TABLE}",
        f"add chain ip {TABLE} input {{ type filter hook input priority -50; policy accept; }}",
        f"add chain ip {TABLE} forward {{ type filter hook forward priority -50; policy accept; }}",
        (
            f"add chain ip {TABLE} postrouting "
            "{ type nat hook postrouting priority 90; policy accept; }"
        ),
        (
            f'add rule ip {TABLE} input iifname "{iface}" ip daddr {OVERLAY_PLACEHOLDER} '
            f"tcp dport {port} ct state new,established accept"
        ),
        f'add rule ip {TABLE} input iifname "{iface}" ct state established,related accept',
        f'add rule ip {TABLE} input iifname "{iface}" drop',
        (f'add rule ip {TABLE} input iifname != "{iface}" tcp dport {port} drop'),
    ]
    if host["name"] == "socrat-0":
        lines.append(
            f'add rule ip {TABLE} forward iifname "{iface}" '
            f'oifname "{cast("str", host["egress_iface"])}" '
            f"ip daddr {cast('str', facts['ssh_address'])} "
            f"tcp dport {cast('int', facts['ssh_port'])} "
            "ct state new,established accept"
        )
        lines.append(
            f'add rule ip {TABLE} forward oifname "{iface}" ct state established,related accept'
        )
        lines.append(
            f'add rule ip {TABLE} postrouting iifname "{iface}" '
            f'oifname "{cast("str", host["egress_iface"])}" '
            f"ip daddr {cast('str', facts['ssh_address'])} "
            f"tcp dport {cast('int', facts['ssh_port'])} "
            f"snat to {cast('str', host['snat_address'])}"
        )
    lines.append(f'add rule ip {TABLE} forward iifname "{iface}" drop')
    body = "\n".join(lines) + "\n"
    return f"""#!/bin/sh
set -eu
if grep -F -q '{OVERLAY_PLACEHOLDER}' "$0"; then
    echo 'refusing to load {TABLE} before the overlay address is enrolled' >&2
    exit 1
fi
nft=$(command -v nft) || {{ echo 'nft is required' >&2; exit 1; }}
tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT
cat >"$tmp" <<'NFT'
{body}NFT
"$nft" -c -f "$tmp"
"$nft" -f "$tmp"
"""


def assign_overlay(script: str, address: object, overlay_cidr: object) -> str:
    """Substitute the concrete overlay IP into the verified firewall script."""
    require(
        ok=bind_allowed(address, overlay_cidr),
        message="overlay address is not a dedicated NetBird address",
    )
    require(
        ok=script.count(OVERLAY_PLACEHOLDER) >= 1,
        message="firewall script lost its overlay token",
    )
    concrete = str(ipaddress.ip_address(cast("str", address)))
    concrete_script: str = script.replace(OVERLAY_PLACEHOLDER, concrete)
    return concrete_script


def firewall_rules(script: str, chain: str) -> list[str]:
    """Extract the rules declared for the given nftables chain from the script."""
    return [
        line for line in script.splitlines() if line.startswith(f"add rule ip {TABLE} {chain} ")
    ]


def _up_script(facts: dict[str, object]) -> str:
    forbidden = "|".join(sorted(FORBIDDEN_IFACES | {"wg-*"}))
    return """#!/bin/sh
set -eu
IFACE={}
case "$IFACE" in
    {}) echo 'refusing existing interface' >&2; exit 1;;
esac
if [ ! -f /etc/netbird-host-router/setup.key ]; then
    echo 'setup key file is missing' >&2
    exit 1
fi
mode=$(stat -c %a /etc/netbird-host-router/setup.key)
case "$mode" in
    400|600) ;;
    *) echo 'setup key file mode must be 0400 or 0600' >&2; exit 1;;
esac
url=$(sed -n 's/^NB_MANAGEMENT_URL=//p' /etc/netbird-host-router/client.env)
case "$url" in
    ""|{}|*[[:space:]]*|*\"*|*\'*|*[;\\$`]*) echo 'management URL is not enrolled' >&2; exit 1;;
esac
if [ -x /usr/local/bin/netbird ]; then
    NB=/usr/local/bin/netbird
else
    NB=$(command -v netbird)
fi
"$NB" service run &
pid=$!
trap 'kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true' EXIT INT TERM
i=0
while [ "$i" -lt 30 ]; do
    if "$NB" status --check live >/dev/null 2>&1; then
        break
    fi
    i=$((i + 1))
    sleep 1
done
set -- \
    --management-url "$url" \
    --setup-key-file /etc/netbird-host-router/setup.key \
    --interface-name "$IFACE" \
    --allow-server-ssh=false \
    --enable-ssh-root=false \
    --enable-ssh-sftp=false \
    --enable-ssh-local-port-forwarding=false \
    --enable-ssh-remote-port-forwarding=false \
    --disable-ipv6=true
if [ "${{NB_DISABLE_SERVER_ROUTES:-}}" = true ]
then
    set -- "$@" --disable-server-routes=true
fi
"$NB" up "$@"
wait "$pid"
""".format(facts["interface"], forbidden, URL_PLACEHOLDER)


def _frontend_source(facts: dict[str, object]) -> str:
    return """# Generated listener. Binds only to an enrolled NetBird overlay address.
import os
import select
import socket
import ssl
import sys

NAME = {name!r}
PORT = {port}
UPSTREAM_IP = {upstream_ip!r}
UPSTREAM_PORT = {upstream_port}
OVERLAY = {overlay!r}
CERT = "/etc/netbird-host-router/frontend.crt"
KEY = "/etc/netbird-host-router/frontend.key"
PROTECTED = {protected!r}


def bind_allowed(address):
    import ipaddress
    try:
        addr = ipaddress.ip_address(address)
        overlay = ipaddress.ip_network(OVERLAY, strict=True)
    except (TypeError, ValueError):
        return False
    if addr.is_unspecified or addr.is_loopback or addr.is_multicast or addr.is_link_local:
        return False
    if addr not in overlay:
        return False
    return not any(addr in ipaddress.ip_network(prefix) for prefix in PROTECTED)


def header_host(payload):
    if not isinstance(payload, (bytes, bytearray)):
        return None
    text = bytes(payload).split(b"\\r\\n\\r\\n", 1)[0].decode("ascii", "replace")
    hosts = []
    for line in text.split("\\r\\n")[1:]:
        if line.lower().startswith("host:"):
            hosts.append(line.split(":", 1)[1].strip().lower())
    if len(hosts) != 1 or not hosts[0]:
        return None
    value = hosts[0]
    if value.startswith("[") or "/" in value or " " in value:
        return None
    if value.count(":") > 1:
        return None
    host = value.rsplit(":", 1)[0] if ":" in value else value
    if host != NAME or not host:
        return None
    return host


def admit(sni, host_header):
    if not isinstance(sni, str) or sni.lower() != NAME:
        return False
    payload = (
        b"GET / HTTP/1.1\\r\\nHost: "
        + host_header.encode("ascii", "replace")
        + b"\\r\\n\\r\\n"
    )
    return header_host(payload) == NAME


def sni_callback(sock, server_name, _ctx):
    if not server_name or server_name.lower() != NAME:
        return ssl.ALERT_DESCRIPTION_UNRECOGNIZED_NAME
    sock.nb_sni = server_name.lower()
    return None


def upstream_context():
    ctx = ssl.create_default_context()
    if ctx.verify_mode != ssl.CERT_REQUIRED or not ctx.check_hostname:
        raise RuntimeError("upstream TLS verification is not the default")
    return ctx


def read_headers(tls):
    data = b""
    while b"\\r\\n\\r\\n" not in data:
        chunk = tls.recv(1024)
        if not chunk:
            break
        data += chunk
        if len(data) > 8192:
            return None
    if b"\\r\\n\\r\\n" not in data:
        return None
    return data


def splice(left, right):
    sockets = [left, right]
    while sockets:
        readable, _, _ = select.select(sockets, [], [], 60)
        if not readable:
            break
        for source in readable:
            dest = right if source is left else left
            chunk = source.recv(16384)
            if not chunk:
                return
            dest.sendall(chunk)


def handle(conn, ctx):
    tls = None
    upstream = None
    try:
        tls = ctx.wrap_socket(conn, server_side=True)
        if getattr(tls, "nb_sni", None) != NAME:
            return
        payload = read_headers(tls)
        if payload is None or header_host(payload) != NAME:
            tls.sendall(
                b"HTTP/1.1 421 Misdirected Request\\r\\nContent-Length: 0\\r\\n"
                b"Connection: close\\r\\n\\r\\n"
            )
            return
        raw = socket.create_connection((UPSTREAM_IP, UPSTREAM_PORT), timeout=10)
        upstream = upstream_context().wrap_socket(raw, server_hostname=NAME)
        upstream.sendall(payload)
        splice(tls, upstream)
    finally:
        for item in (upstream, tls, conn):
            if item is not None:
                try:
                    item.close()
                except OSError:
                    pass


def serve(address):
    if not bind_allowed(address):
        raise SystemExit("refusing frontend bind")
    if not (os.path.isfile(CERT) and os.path.isfile(KEY)):
        raise SystemExit("frontend certificate is missing")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(CERT, KEY)
    ctx.sni_callback = sni_callback
    ctx.set_alpn_protocols(["http/1.1"])
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((address, PORT))
    sock.listen(16)
    while True:
        conn, _addr = sock.accept()
        handle(conn, ctx)


if __name__ == "__main__":
    serve(os.environ.get("NB_OVERLAY_IP", ""))
""".format(
        name=cast("str", facts["frontend_name"]),
        port=cast("int", facts["frontend_port"]),
        upstream_ip=cast("str", facts["upstream_address"]),
        upstream_port=cast("int", facts["upstream_port"]),
        overlay=cast("str", facts["overlay_cidr"]),
        protected=PROTECTED,
    )


def _unit(host: dict[str, object], facts: dict[str, object], image: str, runtime: object) -> str:
    disable = "true" if host["name"] == "socrat-2" else "false"
    common = [
        "[Unit]",
        "Description=NetBird host peer for {}".format(host["name"]),
        "After=network-online.target",
        "[Service]",
        "Type=simple",
        f"Environment=NB_DISABLE_SERVER_ROUTES={disable}",
        "Restart=on-failure",
        "RestartSec=5",
        "MemoryMax={}".format(cast("str", facts["client_memory"]).upper()),
    ]
    if runtime == "docker":
        common.append("NoNewPrivileges=true")
        common.append(
            "ExecStart=/usr/bin/docker run --rm --name netbird-host-router "
            "--cap-drop=ALL --cap-add=NET_ADMIN --cap-add=NET_RAW --cap-add=BPF "
            "--security-opt=no-new-privileges:true --memory={} --memory-swap={} --pids-limit=64 "
            "--read-only --tmpfs=/tmp:rw,noexec,nosuid,size=16m "
            "--network=host --device=/dev/net/tun "
            "-e NB_LOG_FILE=console -e NB_DISABLE_SERVER_ROUTES={} "
            "-v /var/lib/netbird-host-router:/var/lib/netbird "
            "-v /etc/netbird-host-router/setup.key:/etc/netbird-host-router/setup.key:ro "
            "-v /etc/netbird-host-router/client.env:/etc/netbird-host-router/client.env:ro "
            "-v /usr/local/libexec/netbird-host-router/netbird-up.sh:/netbird-up.sh:ro "
            "--entrypoint=/bin/sh {} /netbird-up.sh".format(
                facts["client_memory"], facts["client_memory"], disable, image
            )
        )
    else:
        common.extend(
            [
                "NoNewPrivileges=false",
                "CapabilityBoundingSet=CAP_NET_ADMIN CAP_NET_RAW CAP_BPF",
                "AmbientCapabilities=CAP_NET_ADMIN CAP_NET_RAW CAP_BPF",
                "ExecStart=/usr/local/libexec/netbird-host-router/netbird-up.sh",
            ]
        )
    common.append("[Install]\nWantedBy=multi-user.target\n")
    return "\n".join(common)


def _frontend_unit(facts: dict[str, object]) -> str:
    return """[Unit]
Description=Grafana-only NetBird frontend
After=netbird-host-router.service
[Service]
Type=simple
EnvironmentFile=/run/netbird-host-router/overlay.env
ExecStart=/usr/bin/python3 /usr/local/libexec/netbird-host-router/grafana-frontend.py
NoNewPrivileges=true
CapabilityBoundingSet=
PrivateTmp=true
ProtectSystem=strict
ReadOnlyPaths=/etc/netbird-host-router
MemoryMax={}
RestrictAddressFamilies=AF_INET
[Install]
WantedBy=multi-user.target
""".format(cast("str", facts["frontend_memory"]).upper())


def _playbook(host: dict[str, object]) -> str:
    tasks = """---
- name: Install the reviewed NetBird host-router files for {}
  hosts: "{}"
  become: true
  gather_facts: false
  vars:
    netbird_host_router_apply: false
  tasks:
    - name: Stay render-only until the reviewed variable is set
      ansible.builtin.assert:
        that:
          - netbird_host_router_apply | bool
          - netbird_host_router_interface | default('nb-host') == 'nb-host'
    - name: Install owned unit, firewall script, and frontend
      ansible.builtin.copy:
        src: "{{{{ item.src }}}}"
        dest: "{{{{ item.dest }}}}"
        mode: "{{{{ item.mode }}}}"
      loop:
        - src: netbird-host-router.service
          dest: /etc/systemd/system/netbird-host-router.service
          mode: "0644"
        - src: netbird-grafana-frontend.service
          dest: /etc/systemd/system/netbird-grafana-frontend.service
          mode: "0644"
        - src: table.nft.sh
          dest: /usr/local/libexec/netbird-host-router/table.nft.sh
          mode: "0755"
        - src: netbird-up.sh
          dest: /usr/local/libexec/netbird-host-router/netbird-up.sh
          mode: "0755"
        - src: grafana-frontend.py
          dest: /usr/local/libexec/netbird-host-router/grafana-frontend.py
          mode: "0644"
""".format(host["name"], host["name"])
    if host["name"] == "socrat-0":
        tasks += """        - src: 99-netbird-host-router.conf
          dest: /etc/sysctl.d/99-netbird-host-router.conf
          mode: "0644"
"""
    tasks += """    - name: Load only the owned firewall table
      ansible.builtin.command: /usr/local/libexec/netbird-host-router/table.nft.sh
"""
    return tasks


def _client_env(facts: dict[str, object]) -> str:
    url = facts["management_url"] or URL_PLACEHOLDER
    return f"NB_MANAGEMENT_URL={url}\n"


def assert_clean(filename: str, content: str) -> None:
    """Require that a rendered file contains no forbidden privilege-escalation markers."""
    markers: tuple[str, ...] = EXECUTABLE_MARKERS
    if filename == "grafana-frontend.py":
        markers = (
            "/etc/wireguard",
            "wg-quick",
            "wg set",
            "wg addconf",
            "authorized_keys",
            "sshd_config",
            "--privileged",
            "--allow-server-ssh=true",
            "docker.sock",
            "/etc/ssh",
            "ip route",
            "ip rule",
        )
    for marker in markers:
        require(
            ok=marker not in content,
            message=f"{filename} contains forbidden marker {marker}",
        )


def render_host(host: dict[str, object], facts: dict[str, object], image: str) -> dict[str, str]:
    """Render and host-verify every deployment file for one host."""
    runtime = host["runtime"] or "docker"
    files = {
        "netbird-host-router.service": _unit(host, facts, image, runtime),
        "netbird-grafana-frontend.service": _frontend_unit(facts),
        "table.nft.sh": _nft(host, facts),
        "netbird-up.sh": _up_script(facts),
        "grafana-frontend.py": _frontend_source(facts),
        "client.env": _client_env(facts),
        "install.yml": _playbook(host),
    }
    if host["name"] == "socrat-0":
        files["99-netbird-host-router.conf"] = "net.ipv4.ip_forward=1\n"
    for name, content in files.items():
        assert_clean(name, content)
        require(
            ok="--allow-server-ssh=false" in files["netbird-up.sh"],
            message="NetBird SSH must be off",
        )
    if host["name"] == "socrat-2":
        require(
            ok="10.250.0.2" not in files["table.nft.sh"],
            message="socrat-2 firewall must not target its own SSH address",
        )
        require(
            ok="ip_forward" not in "\n".join(files.values()),
            message="socrat-2 plan must not enable forwarding",
        )
        require(
            ok="NB_DISABLE_SERVER_ROUTES=true" in files["netbird-host-router.service"],
            message="socrat-2 must disable NetBird server routes",
        )
    else:
        require(
            ok="NB_DISABLE_SERVER_ROUTES=false" in files["netbird-host-router.service"],
            message="socrat-0 keeps server routes so the single SSH forward can be advertised",
        )
        forward = firewall_rules(files["table.nft.sh"], "forward")
        require(
            ok=any(
                cast("str", facts["ssh_address"]) in line
                and f"dport {cast('int', facts['ssh_port'])}" in line
                and line.endswith("accept")
                for line in forward
            ),
            message="socrat-0 forward rule missing",
        )
        require(
            ok=not any(
                f"dport {cast('int', facts['ssh_port'])}" in line
                for line in firewall_rules(files["table.nft.sh"], "input")
            ),
            message="socrat-0 must not accept SSH on INPUT",
        )
    return files


def build(facts: dict[str, object]) -> tuple[dict[str, object], dict[str, dict[str, str]]]:
    """Build the full plan document and rendered file set from the validated facts."""
    facts = validate(facts)
    image = client_image()
    blockers, notes = blockers_for(facts)
    hosts = _host_map(facts)
    rendered = {name: render_host(hosts[name], facts, image) for name in HOSTS}
    digests = {
        name: {
            filename: hashlib.sha256(content.encode()).hexdigest()
            for filename, content in files.items()
        }
        for name, files in rendered.items()
    }
    plan = {
        "schema_version": 1,
        "apply_allowed": not blockers,
        "blockers": blockers,
        "notes": notes,
        "image": image,
        "interface": facts["interface"],
        "overlay_cidr": facts["overlay_cidr"],
        "ssh": {
            "address": facts["ssh_address"],
            "port": facts["ssh_port"],
            "routers": ["socrat-0"],
            "destination": "socrat-2",
            "destination_delivery": "input",
            "ha": False,
        },
        "grafana": {
            "mode": "separate-overlay-destinations",
            "port": facts["frontend_port"],
            "name": facts["frontend_name"],
            "upstream": (
                f"{cast('str', facts['upstream_address'])}:{cast('int', facts['upstream_port'])}"
            ),
            "shared_vip_published": False,
            "policies": ["overlay-peer:socrat-0", "overlay-peer:socrat-2"],
        },
        "roles": roles(facts),
        "digests": digests,
    }
    return plan, rendered


def _outside_worktree(path: str) -> bool:
    resolved = Path(path).resolve()
    return not resolved.is_relative_to(ROOT.resolve())


def write_plan(out: str, plan: dict[str, object], rendered: dict[str, dict[str, str]]) -> None:
    """Materialize the digested plan and per-host rendered files into a new directory."""
    require(ok=_outside_worktree(out), message="--out must be outside the Git worktree")
    target = Path(out)
    require(ok=not target.exists(), message="--out must be a new directory")
    target.mkdir(parents=True)
    (target / "plan.json").write_text(json.dumps(plan, indent=2, sort_keys=True) + "\n")
    for name, files in rendered.items():
        host_dir = target / name
        host_dir.mkdir()
        for filename, content in files.items():
            path = host_dir / filename
            path.write_text(content)
            if filename.endswith((".sh", ".py")):
                path.chmod(0o755 if filename.endswith(".sh") else 0o644)


def _safe_rel(rel: str) -> Path:
    path = Path(rel)
    require(ok=not path.is_absolute() and ".." not in path.parts, message="owned path escapes")
    require(
        ok="wireguard" not in path.parts and "ssh" not in path.parts,
        message="owned path collides with existing config",
    )
    return path


OWNED = {
    "etc/systemd/system/netbird-host-router.service": (
        "netbird-host-router.service",
        0o644,
    ),
    "etc/systemd/system/netbird-grafana-frontend.service": (
        "netbird-grafana-frontend.service",
        0o644,
    ),
    "etc/netbird-host-router/client.env": ("client.env", 0o644),
    "usr/local/libexec/netbird-host-router/table.nft.sh": ("table.nft.sh", 0o755),
    "usr/local/libexec/netbird-host-router/netbird-up.sh": ("netbird-up.sh", 0o755),
    "usr/local/libexec/netbird-host-router/grafana-frontend.py": (
        "grafana-frontend.py",
        0o644,
    ),
    "usr/local/libexec/netbird-host-router/install.yml": ("install.yml", 0o644),
}


def apply_tree(
    plan_dir: str | Path, root: str | Path, host: str, overlay_ip: str | None = None
) -> list[str]:
    """Verify digests and write the reviewed files into the target root directory."""
    plan_dir = Path(plan_dir)
    root = Path(root)
    plan = json.loads((plan_dir / "plan.json").read_text())
    require(ok=plan.get("apply_allowed") is True, message="apply refused: blockers remain")
    require(ok=host in HOSTS, message="unknown host")
    files = {}
    for filename, digest in plan["digests"][host].items():
        content = (plan_dir / host / filename).read_text()
        require(
            ok=hashlib.sha256(content.encode()).hexdigest() == digest,
            message="plan file digest mismatch: " + filename,
        )
        assert_clean(filename, content)
        files[filename] = content
    if overlay_ip is not None:
        files["table.nft.sh"] = assign_overlay(
            files["table.nft.sh"], overlay_ip, plan["overlay_cidr"]
        )
    root.mkdir(parents=True, exist_ok=True)
    mapping = dict(OWNED)
    if host == "socrat-0":
        mapping["etc/sysctl.d/99-netbird-host-router.conf"] = (
            "99-netbird-host-router.conf",
            0o644,
        )
    written = []
    for rel, (filename, mode) in mapping.items():
        rel_path = _safe_rel(rel)
        dest = (root / rel_path).resolve()
        require(ok=dest.is_relative_to(root.resolve()), message="destination escapes --root")
        require(ok=not dest.is_symlink(), message="refusing symlink destination")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(files[filename])
        dest.chmod(mode)
        written.append(str(rel_path))
    state = root / "var/lib/netbird-host-router"
    state.mkdir(parents=True, exist_ok=True)
    state.chmod(0o700)
    return written


def main(argv: list[str]) -> int:
    """Dispatch the check, plan, or apply subcommand."""
    parser = argparse.ArgumentParser(
        description="Plan NetBird peers on existing socrat-0 and socrat-2 hosts"
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("check", "plan"):
        command = sub.add_parser(name)
        command.add_argument("--facts")
        if name == "plan":
            command.add_argument("--out", required=True)
    apply_cmd = sub.add_parser("apply")
    apply_cmd.add_argument("--plan", required=True)
    apply_cmd.add_argument("--root", required=True)
    apply_cmd.add_argument("--host", required=True, choices=list(HOSTS))
    apply_cmd.add_argument("--overlay-ip")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "apply":
            written = apply_tree(args.plan, args.root, args.host, args.overlay_ip)
            print("\n".join(written))
            return 0
        facts = default_facts() if not args.facts else json.loads(Path(args.facts).read_text())
        plan, rendered = build(facts)
        if args.cmd == "check":
            print(
                json.dumps(
                    {
                        "apply_allowed": plan["apply_allowed"],
                        "blockers": plan["blockers"],
                    },
                    indent=2,
                )
            )
            return 0 if plan["apply_allowed"] else 2
        write_plan(args.out, plan, rendered)
        print(args.out)
        return 0 if plan["apply_allowed"] else 2
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
