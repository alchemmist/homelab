#!/usr/bin/env python3
"""Render the repository topology atlas offline, from the repository root."""

import base64
import collections
import html
import xml.etree.ElementTree as ET
from pathlib import Path

import yaml


def main() -> None:
    """Render the atlas from local manifests and icons, then validate it before writing."""
    s = [
        """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 2240 2120" role="img" aria-labelledby="t d"><title id="t">Socrat • infrastructure atlas</title><desc id="d">Logical map of web entrances, the home ingress VIP, six WireGuard nodes and selected service dependencies.</desc><defs><pattern id="grid" width="18" height="18" patternUnits="userSpaceOnUse"><circle cx="1" cy="1" r="1" fill="#273743"/></pattern><linearGradient id="panel" x2="1" y2="1" gradientUnits="objectBoundingBox"><stop stop-color="#192a35"/><stop offset="1" stop-color="#101923"/></linearGradient></defs><rect width="2240" height="2120" fill="#09121b"/><rect width="2240" height="2120" fill="url(#grid)"/>"""
    ]
    w = s.append
    ice = "#77c8fc"
    mint = "#68e1be"
    wide_panel_min_width = 500
    source_row_max_chars = 42
    gold = "#f5b76d"
    pink = "#bca2fd"
    white = "#edf4f6"
    grey = "#a7bcca"

    def text(
        x: int,
        y: int,
        value: str,
        *,
        size: int = 17,
        color: str = white,
        weight: int = 450,
        mono: bool = False,
    ) -> None:
        font = "monospace" if mono else "system-ui,sans-serif"
        w(
            f'<text x="{x}" y="{y}" font-family="{font}" font-size="{size}" '
            f'font-weight="{weight}" fill="{color}">{html.escape(value)}</text>'
        )

    def label(x: int, y: int, value: str, color: str = grey) -> None:
        text(x, y, value, size=13, color=color, weight=650, mono=True)

    def rect(
        x: int,
        y: int,
        width: int,
        height: int,
        *,
        stroke: str = "#395061",
        fill: str = "url(#panel)",
        radius: int = 12,
    ) -> None:
        w(
            f'<rect x="{x}" y="{y}" width="{width}" height="{height}" '
            f'rx="{radius}" fill="{fill}" stroke="{stroke}"/>'
        )

    def wire(path: str, color: str, dash: str = "") -> None:
        w(
            f'<path d="{path}" fill="none" stroke="{color}" stroke-width="3" '
            f'stroke-linejoin="round" stroke-dasharray="{dash or "none"}"/>'
        )

    def port(x: int, y: int, color: str) -> None:
        rect(x - 9, y - 5, 18, 10, stroke=color, fill="#09121b", radius=2)

    def logo(x: int, y: int, key: str, size: int = 28) -> None:
        icon = Path("assets/service-icons") / f"{key}.svg"
        data = base64.b64encode(icon.read_bytes()).decode()
        w(
            f'<image x="{x}" y="{y}" width="{size}" height="{size}" '
            f'href="data:image/svg+xml;base64,{data}"/>'
        )

    def section(x: int, y: int, value: str, color: str) -> None:
        label(x, y, value, color)
        wire(f"M{x} {y + 10} h58", color)

    text(42, 72, "Socrat", size=54, color=white, weight=760)
    text(228, 72, "Infrastructure atlas", size=43, color=grey, weight=400)
    label(43, 105, "FIELD GUIDE   /   NETWORK, COMPUTE & SERVICE PLACEMENT")
    label(1270, 77, "GIT DESIRED STATE   /   01")
    rect(40, 146, 335, 359)
    section(61, 180, "01   READING THE MAP", mint)
    for i, (c, k, v) in enumerate(
        [
            (gold, "PUBLIC WEB", "Hostname-specific entrances"),
            (ice, "HOME LAN", "Router, VIP and LAN addresses"),
            (mint, "WG-SOCRAT", "Encrypted node overlay"),
            (pink, "APPLICATION", "Kubernetes workloads"),
        ]
    ):
        y = 223 + 66 * i
        wire(f"M62 {y} h34", c, "5 4" if i == 0 else "")
        port(97, y, c)
        label(116, y + 4, k, c)
        text(62, y + 29, v, size=16)
    text(62, 481, "Lines are logical, not physical cables.", size=15, color=grey)
    w(
        '<path d="M733 199 Q702 198 701 176 Q699 151 728 147 Q742 111 777 130 Q799 109 825 133 Q850 131 858 152 Q892 155 888 179 Q887 199 857 199 Z" fill="#263646" stroke="#e8b26a"/>'
    )
    text(743, 176, "Internet", size=20, color=white, weight=700)
    wire("M795 199 V234 H590 V267 M795 234 H1328 V267 M993 234 V267", gold, "6 6")
    for x, k, title, rows in [
        (
            401,
            "HOME   /   WAN2",
            "Rotek RX-23302",
            ["HTTP + HTTPS  →  ingress VIP", "192.168.0.250   •   keepalived"],
        ),
        (
            805,
            "NL   /   VPS",
            "Netherlands",
            ["Traefik edge ingress", "Entrance node  /  socrat-2"],
        ),
        (
            1200,
            "MOW   /   VPS",
            "Moscow",
            ["Traefik Moscow · VPN transit", "Entrance node  /  socrat-4"],
        ),
    ]:
        rect(x, 267, 355, 124, stroke=gold)
        label(x + 18, 293, k, gold)
        text(x + 18, 325, title, size=25, color=white, weight=720)
        text(x + 18, 352, rows[0])
        text(x + 18, 376, rows[1], size=16, color=grey)
        port(x + 178, 267, gold)
    wire("M579 391 V421 H481 V441 M579 421 H678 V441", ice)
    for x, v in [(407, "socrat-0  •  .23"), (602, "socrat-1  •  .24")]:
        rect(x, 441, 184, 39, stroke=ice)
        text(x + 12, 466, v, size=17)
    text(819, 438, "Entrance policy follows the hostname.", size=21, color=white, weight=600)
    text(
        819,
        469,
        "Three sites in Git do not imply three interchangeable backends.",
        size=18,
        color=grey,
    )
    section(42, 550, "02   COMPUTE FABRIC", mint)
    wire("M64 607 H1536", mint)
    rect(579, 585, 442, 44, stroke=mint, fill="#112c2a")
    text(611, 614, "wg-socrat    /    WireGuard overlay", size=21, color=mint, weight=650)
    nodes = [
        (
            "0",
            "1",
            "Home server",
            "LAN 192.168.0.23",
            "NFS • RustFS",
            "GPU inference",
            "Qwen3.8-27B-INT4",
        ),
        (
            "1",
            "3",
            "Home server",
            "LAN 192.168.0.24",
            "SPI GitHub broker",
            "Home ingress VIP",
            "Failover peer",
        ),
        (
            "2",
            "2",
            "Netherlands VPS",
            "Edge site / NL",
            "Traefik edge",
            "k3s server",
            "External etcd voter",
        ),
        (
            "3",
            "5",
            "Home laptop",
            "Ethernet + Wi-Fi",
            "k3s agent",
            "HDD-backed node",
            "No API server",
        ),
        (
            "4",
            "40",
            "Moscow VPS",
            "Transit site / MOW",
            "VPN transit",
            "1 GiB memory",
            "Restricted scheduling",
        ),
        (
            "5",
            "41",
            "Debian KVM",
            "Proxmox / VM105",
            "Headless compute",
            "App controller",
            "Persistent app data",
        ),
    ]
    for i, (idx, ip, title, sub, *rows) in enumerate(nodes):
        x = 40 + 255 * i
        c = mint
        wire(f"M{x + 118} {629 if i in (2, 3) else 607} V651", c)
        rect(x, 651, 238, 211)
        port(x + 118, 651, c)
        label(x + 16, 678, "NODE / 0" + idx, c)
        text(x + 16, 710, "socrat-" + idx, size=27, color=white, weight=700)
        text(x + 16, 735, "10.250.0." + ip, size=15, color=mint, weight=500, mono=True)
        text(x + 16, 766, title, size=19, color=white, weight=650)
        text(x + 16, 790, sub, size=15, color=grey)
        text(x + 16, 819, rows[0], size=16)
        text(x + 16, 844, rows[1] + " / " + rows[2] if i == 1 else rows[2], size=14, color=grey)
    section(42, 913, "03   SERVICE PLACEMENT", pink)
    text(1030, 913, "Selected workloads • not a live scheduling view", size=16, color=grey)
    for x, y, width, k, title, items in [
        (
            40,
            944,
            454,
            "HOST  /  SOCRAT-0",
            "Storage & inference",
            [
                ("rustfs", "RustFS", "Object storage"),
                ("", "NFS", "Shared filesystem"),
                ("", "vLLM", "NVIDIA GPU · Qwen INT4"),
            ],
        ),
        (
            518,
            944,
            1042,
            "HOST  /  VM105",
            "Management & application workloads",
            [
                ("argocd", "Argo CD", "Application controller"),
                ("rancher", "Rancher", "Cluster management"),
                ("wiki", "Socrat Wiki", "Runtime PVC"),
                ("n8n", "n8n", "Workflow automation"),
                ("open-webui", "Open WebUI", "Chat frontend"),
                ("litellm", "LiteLLM", "Model gateway"),
                ("searxng", "SearXNG", "Search"),
                ("monori", "Monori", "Frontend + backend"),
                ("lms", "LMS", "Application"),
            ],
        ),
    ]:
        rect(x, y, width, 240, stroke=pink)
        label(x + 18, y + 28, k, pink)
        text(x + 18, y + 60, title, size=26, color=white, weight=690)
        cols = 1 if width < wide_panel_min_width else 3
        for j, (icon, name, detail) in enumerate(items):
            a = x + 16 + j % cols * ((width - 28) // cols)
            b = y + 78 + j // cols * 51
            cw = (width - 38) // cols
            rect(a, b, cw, 46, stroke="#344856", fill="#172530", radius=6)
            if icon:
                logo(a + 9, b + 8, icon, 30)
            else:
                label(a + 9, b + 28, "FS" if name == "NFS" else "AI", mint)
            text(a + 50, b + 20, name, size=16, color=white, weight=670)
            text(a + 50, b + 37, detail, size=14, color=grey)
    section(42, 1230, "04   FOLLOW A REQUEST", ice)
    for i, (title, stages) in enumerate(
        [
            ("LLM coordination", ["LiteLLM", "Redis / TLS", "Shared limits"]),
            ("Application state", ["Grafana", "pg-common-rw", "PostgreSQL"]),
            ("Metrics query", ["Grafana MCP", "Grafana", "Thanos"]),
        ]
    ):
        x = 40 + 512 * i
        rect(x, 1260, 493, 137)
        text(x + 15, 1295, title, size=21, color=white, weight=680)
        wire(f"M{x + 30} 1334 h425", ice)
        for j, st in enumerate(stages):
            a = x + 14 + j * 157
            rect(a, 1314, 143, 41, stroke=ice, fill="#152633", radius=6)
            text(a + 8, 1340, st, size=15)
        label(
            x + 16,
            1380,
            [
                "COORDINATION ≠ RESPONSE CACHE",
                "SINGLE REPLICA · EXTERNAL DB",
                "READ-ONLY METRICS PATH",
            ][i],
            grey,
        )
    label(
        42,
        1451,
        "SOURCES   /   ANSIBLE INVENTORY   •   ROUTER MAPPINGS   •   WEB ENTRANCES   •   ARGO CD   •   WORKLOAD PLACEMENT",
    )
    w(
        '<g transform="translate(204 674)" stroke="#69bda9" stroke-width="1.7" fill="#172a31"><rect y="0" width="46" height="12" rx="3"/><path d="M5 6h15m13 0h2m4 0h2"/><rect y="16" width="46" height="12" rx="3"/><path d="M5 22h15m13 0h2m4 0h2"/></g>\n<g transform="translate(459 674)" stroke="#69bda9" stroke-width="1.7" fill="#172a31"><rect y="0" width="46" height="12" rx="3"/><path d="M5 6h15m13 0h2m4 0h2"/><rect y="16" width="46" height="12" rx="3"/><path d="M5 22h15m13 0h2m4 0h2"/></g>\n<g transform="translate(714 674)" stroke="#69bda9" stroke-width="1.7" fill="#172a31"><rect y="0" width="46" height="12" rx="3"/><path d="M5 6h15m13 0h2m4 0h2"/><rect y="16" width="46" height="12" rx="3"/><path d="M5 22h15m13 0h2m4 0h2"/></g>\n<g transform="translate(969 674)" stroke="#69bda9" stroke-width="1.7" fill="#172a31"><rect x="1" y="1" width="40" height="26" rx="3"/><path d="M1 30h40l5 4H-4z"/></g>\n<g transform="translate(1224 674)" stroke="#69bda9" stroke-width="1.7" fill="#172a31"><rect y="0" width="46" height="12" rx="3"/><path d="M5 6h15m13 0h2m4 0h2"/><rect y="16" width="46" height="12" rx="3"/><path d="M5 22h15m13 0h2m4 0h2"/></g>\n<g transform="translate(1479 674)" stroke="#69bda9" stroke-width="1.7" fill="#172a31"><rect x="8" y="0" width="37" height="24" rx="3"/><rect x="0" y="9" width="37" height="24" rx="3"/><path d="m9 15 5 5-5 5m10 0h8"/></g>\n<g transform="translate(685 294)" fill="#15242c" stroke="#f5b76d" stroke-width="2"><path d="M3 20V0m45 20V0"/><rect y="20" width="52" height="19" rx="4"/><path d="M7 29h3m5 0h3m5 0h3m8 0h10"/></g>'
    )
    cyan = "#73d7de"
    x = 1590

    def head(x: int, y: int, k: str, v: str, c: str) -> None:
        label(x, y, k, c)
        text(x, y + 36, v, size=27, color=white, weight=700)

    def bar(x: int, y: int, a: int, h: int, c: str) -> None:
        rect(x, y, a, h, stroke=c, fill=c, radius=2)

    head(x, 54, "TECHNICAL CUTAWAYS   /   A—C", "Inside the platform", mint)
    rect(x, 146, 610, 359, stroke=gold)
    head(
        x + 22,
        177,
        "A  /  HOME     •     ROTEK RX-23302",
        "WAN2 forwarding table",
        gold,
    )
    label(x + 25, 249, "LISTENER")
    label(x + 186, 249, "DESTINATION")
    label(x + 403, 249, "PURPOSE")
    rs = yaml.safe_load(Path("ansible/vars/router-static-mappings.yml").read_text())[
        "router_static_mappings"
    ]
    for j, r in enumerate(rs):
        y = 264 + j * 30
        rect(x + 15, y, 579, 26, stroke="#2b3c49", fill="#172430", radius=4)
        text(
            x + 25,
            y + 18,
            str(r["external_port"]) + " / " + r["protocol"].upper(),
            size=15,
            color=gold,
            weight=500,
            mono=True,
        )
        text(
            x + 186,
            y + 18,
            str(r["destination_address"]) + ":" + str(r["destination_port"]),
            size=15,
            color=white,
            weight=500,
            mono=True,
        )
        text(x + 403, y + 18, r["name"].removeprefix("socrat-"), size=15)
    text(x + 20, 493, "Managed rules only • not a scan of open ports.", size=15, color=grey)
    rect(x, 540, 610, 322, stroke=mint)
    head(x + 22, 574, "B  /  SOCRAT-0     •     GPU WORKER", "Inference engine", mint)
    rect(x + 22, 643, 164, 103, stroke=mint, fill="#18332f", radius=7)
    for xx in (x + 67, x + 142):
        w(f'<circle cx="{xx}" cy="692" r="29" fill="#0c1a21" stroke="{mint}"/>')
        for angle in range(0, 360, 60):
            w(
                f'<path d="M{xx} 686 q-13 -23 2 -19 q14 5 4 19z" transform="rotate({angle} {xx} 692)" fill="#48887c"/>'
            )
    for j in range(12):
        bar(x + 32 + j * 10, 747, 6, 6, gold)
    text(x + 211, 659, "Qwen3.8-27B-INT4", size=22, color=white, weight=700)
    text(x + 211, 690, "1 NVIDIA GPU  /  bfloat16 compute", size=17)
    text(x + 211, 716, "FP8 KV cache  /  114,688-token context", size=17)
    text(x + 211, 742, "40 Gi model cache  /  local-path", size=17)
    for j, (metric, capacity) in enumerate(
        [("CPU", "2 → 8 cores"), ("MEMORY", "10 → 24 Gi"), ("SEQUENCES", "1 at a time")]
    ):
        rect(x + 21 + j * 194, 780, 183, 59, stroke="#32514d")
        label(x + 32 + j * 194, 801, metric, mint)
        text(x + 32 + j * 194, 827, capacity, size=18)
    rect(x, 894, 610, 504, stroke=ice)
    head(
        x + 22,
        932,
        "C  /  VM105     •     NODE-LOCAL STORAGE",
        "Where writes land",
        ice,
    )
    for j, (k, path) in enumerate(
        [
            ("local-hdd", "/mnt/files/homelab/volumes"),
            ("local-ssd", "/var/lib/rancher/k3s/fast-storage"),
        ]
    ):
        y = 998 + j * 48
        rect(x + 20, y, 570, 39, stroke=ice, fill="#142733", radius=5)
        label(x + 33, y + 25, k, ice)
        text(x + 170, y + 25, path, size=17)
    label(x + 22, 1123, "STATIC PV   /   SOCrat-5".upper(), ice)
    label(x + 492, 1123, "CAPACITY", ice)
    pv = [
        (d["metadata"]["name"], d["spec"]["capacity"]["storage"])
        for f in sorted(Path("deploy/storage").glob("*socrat5.yaml"))
        for d in yaml.safe_load_all(f.read_text())
        if d and d.get("kind") == "PersistentVolume"
    ]
    for j, (k, v) in enumerate(pv):
        y = 1148 + j * 28
        bar(x + 23, y - 10, 4, 12, ice)
        text(x + 39, y, k, size=16)
        text(x + 496, y, v, size=16, color=ice, weight=650, mono=True)
    text(x + 22, 1390, "Declared capacity, not disk usage or backup coverage.", size=16, color=grey)
    apps: collections.defaultdict[str, list[str]] = collections.defaultdict(list)
    for f in Path("deploy/argocd/apps").glob("*.yaml"):
        d = yaml.safe_load(f.read_text())
        apps[d["spec"]["destination"].get("namespace", "cluster scope")].append(
            d["metadata"]["name"]
        )
    head(
        42,
        1510,
        "05   /   GITOPS RELEASE INVENTORY",
        "Argo CD applications by destination namespace",
        pink,
    )
    text(
        1450,
        1545,
        f"{sum(map(len, apps.values()))} Applications   /   {len(apps)} destination groups",
        size=22,
        color=pink,
        weight=600,
    )
    columns: list[list[tuple[str, list[str], int]]] = [[] for _ in range(5)]
    height = [0] * 5
    for ns, applications in sorted(apps.items(), key=lambda t: (-len(t[1]), t[0])):
        i = height.index(min(height))
        rows = []
        for application in sorted(applications):
            if rows and len(rows[-1]) + len(application) < source_row_max_chars:
                rows[-1] += " · " + application
            else:
                rows.append(application)
        h = 48 + len(rows) * 23
        columns[i].append((ns, rows, h))
        height[i] += h + 9
    for i, col in enumerate(columns):
        x = 40 + 436 * i
        y = 1585
        c = [pink, ice, mint, gold, cyan][i]
        for ns, rows, h in col:
            rect(x, y, 416, h, stroke="#384b5c")
            bar(x + 1, y + 12, 3, 20, c)
            text(x + 14, y + 27, ns, size=19, color=c, weight=660)
            for j, row in enumerate(rows):
                text(x + 14, y + 54 + 23 * j, row, size=15)
            y += h + 9
    atlas_height = 1585 + max(height) + 80
    s[0] = (
        s[0]
        .replace("2240 2120", f"2240 {atlas_height}")
        .replace('width="2240" height="2120"', f'width="2240" height="{atlas_height}"')
    )
    label(
        42,
        atlas_height - 30,
        "SOURCE INDEX   /   ansible/vars/router-static-mappings.yml     •     deploy/vllm/profiles     •     deploy/storage     •     deploy/argocd/apps",
    )
    w(
        '<path d="m201 1329 6 5-6 5" fill="none" stroke="#77c8fc" stroke-width="2"/>\n<path d="m358 1329 6 5-6 5" fill="none" stroke="#77c8fc" stroke-width="2"/>\n<path d="m713 1329 6 5-6 5" fill="none" stroke="#77c8fc" stroke-width="2"/>\n<path d="m870 1329 6 5-6 5" fill="none" stroke="#77c8fc" stroke-width="2"/>\n<path d="m1225 1329 6 5-6 5" fill="none" stroke="#77c8fc" stroke-width="2"/>\n<path d="m1382 1329 6 5-6 5" fill="none" stroke="#77c8fc" stroke-width="2"/>\n<path d="M756 371 H776 V515 H1576 V288 H1590" fill="none" stroke="#f5b76d" stroke-width="1.5" stroke-dasharray="3 5"/><circle cx="756" cy="371" r="3" fill="#f5b76d"/><text x="1150" y="509" font-family="monospace" font-size="13" fill="#f5b76d">WAN2 RULE DETAIL → A</text></svg>'
    )
    output = "\n".join(s) + "\n"
    ET.fromstring(output)
    Path("docs/platform/socrat-topology.svg").write_text(output, encoding="utf-8")


if __name__ == "__main__":
    main()
