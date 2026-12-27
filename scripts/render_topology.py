"""Render the repository topology atlas offline, from the repository root."""

import base64
import collections
import html
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import cast

import yaml

NARROW_PANEL_MAX_WIDTH = 500
APP_ROW_JOIN_LIMIT = 42


def main() -> None:
    """Render the atlas as one ordered sequence of shared drawing-closure calls.

    Cutaways A-C are stylized illustrations (GPU board, router table, storage
    layout) and the lower deck packs the Argo CD inventory into dynamic
    columns; every section reads the same helper closures and scalar cursor
    state defined above it.
    """
    s = [
        """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 2240 2120" role="img" aria-labelledby="t d"><title id="t">Socrat • infrastructure atlas</title><desc id="d">Per-host HTTPS selection: HOME, then Moscow, then NL. Logical map of web entrances, the home ingress VIP, six WireGuard nodes and selected service dependencies.</desc><defs><pattern id="grid" width="18" height="18" patternUnits="userSpaceOnUse"><circle cx="1" cy="1" r="1" fill="#273743"/></pattern><linearGradient id="panel" x2="1" y2="1" gradientUnits="objectBoundingBox"><stop stop-color="#192a35"/><stop offset="1" stop-color="#101923"/></linearGradient></defs><rect width="2240" height="2120" fill="#09121b"/><rect width="2240" height="2120" fill="url(#grid)"/>"""
    ]
    w = s.append
    ice = "#77c8fc"
    mint = "#68e1be"
    gold = "#f5b76d"
    pink = "#bca2fd"
    white = "#edf4f6"
    grey = "#a7bcca"

    def text(
        x: float,
        y: float,
        v: str,
        n: int = 17,
        c: str = white,
        b: int = 450,
        *,
        mono: bool = False,
    ) -> None:
        w(
            f'<text x="{x}" y="{y}" font-family="{("monospace" if mono else "system-ui,sans-serif")}" font-size="{n}" font-weight="{b}" fill="{c}">{html.escape(v)}</text>'
        )

    def label(x: float, y: float, v: str, c: str = grey) -> None:
        text(x, y, v, 13, c, 650, mono=True)

    def rect(
        x: float,
        y: float,
        a: float,
        h: float,
        c: str = "#395061",
        f: str = "url(#panel)",
        r: float = 12,
    ) -> None:
        w(f'<rect x="{x}" y="{y}" width="{a}" height="{h}" rx="{r}" fill="{f}" stroke="{c}"/>')

    def wire(d: str, c: str, dash: str = "") -> None:
        w(
            f'<path d="{d}" fill="none" stroke="{c}" stroke-width="3" stroke-linejoin="round" stroke-dasharray="{dash or "none"}"/>'
        )

    def port(x: float, y: float, c: str) -> None:
        rect(x - 9, y - 5, 18, 10, c, "#09121b", 2)

    def logo(x: float, y: float, k: str, size: float = 28) -> None:
        p = Path("assets/service-icons/" + k + ".svg")
        data = base64.b64encode(p.read_bytes()).decode()
        w(
            f'<image x="{x}" y="{y}" width="{size}" height="{size}" href="data:image/svg+xml;base64,{data}"/>'
        )

    def section(x: float, y: float, v: str, c: str) -> None:
        label(x, y, v, c)
        wire(f"M{x} {y + 10} h58", c)

    text(42, 72, "Socrat", 54, white, 760)
    text(228, 72, "Infrastructure atlas", 43, grey, 400)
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
        text(62, y + 29, v, 16)
    text(62, 481, "Lines are logical, not physical cables.", 15, grey)
    sites = yaml.safe_load(Path("deploy/public-web/entrances.yaml").read_text())["replicas"]
    owners = yaml.safe_load(
        Path("ansible/inventory/group_vars/public_zone_writers.yml").read_text()
    )["public_dns_self_ip_owners"]
    rect(401, 146, 1154, 83, gold)
    label(421, 172, f"PUBLIC WEB DNS   /   {len(owners)} MANAGED NAMES", gold)
    text(421, 206, "One A per hostname", 24, white, 700)
    text(795, 178, "socrat-4 tests HTTPS in order; first matching entrance wins.", 19)
    text(795, 207, "No match or selector offline: retain the last decision.", 17, grey)
    wire("M983 229 V267 M579 267 V247 H1378 V267", gold, "6 6")
    for x, k, title, rows in [
        (
            401,
            "1   /   PREFERRED",
            "HOME · WAN2",
            [f"ns1  /  {sites['home']['publicIP']}", "Rotek → ingress VIP 192.168.0.250"],
        ),
        (
            805,
            "2   /   FIRST FALLBACK",
            "Moscow",
            [f"ns3  /  {sites['moscow']['publicIP']}", "Traefik Moscow  /  socrat-4"],
        ),
        (
            1200,
            "3   /   LAST FALLBACK",
            "Netherlands",
            [f"ns2  /  {sites['nl']['publicIP']}", "Traefik edge  /  socrat-2"],
        ),
    ]:
        rect(x, 267, 355, 124, gold)
        label(x + 18, 293, k, gold)
        text(x + 18, 325, title, 25, white, 720)
        text(x + 18, 352, rows[0])
        text(x + 18, 376, rows[1], 16, grey)
        port(x + 178, 267, gold)
    wire("M579 391 V421 H481 V441 M579 421 H678 V441", ice)
    for x, v in [(407, "socrat-0  •  .23"), (602, "socrat-1  •  .24")]:
        rect(x, 441, 184, 39, ice)
        text(x + 12, 466, v, 17)
    label(819, 421, "PUBLICATION   /   COREDNS WRITERS ON SOCRAT-0, 1, 2, 4", gold)
    text(819, 451, "All three authorities serve the selected A after refresh.", 20)
    text(819, 479, "TTL 60 s; resolver caches may lag. NS, mail and VPN stay fixed.", 17, grey)
    section(42, 550, "02   COMPUTE FABRIC", mint)
    wire("M64 607 H1536", mint)
    rect(579, 585, 442, 44, mint, "#112c2a")
    text(611, 614, "wg-socrat    /    WireGuard overlay", 21, mint, 650)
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
        text(x + 16, 710, "socrat-" + idx, 27, white, 700)
        text(x + 16, 735, "10.250.0." + ip, 15, mint, 500, mono=True)
        text(x + 16, 766, title, 19, white, 650)
        text(x + 16, 790, sub, 15, grey)
        text(x + 16, 819, rows[0], 16)
        text(x + 16, 844, rows[1] + " / " + rows[2] if i == 1 else rows[2], 14, grey)
    section(42, 913, "03   SERVICE PLACEMENT", pink)
    text(1030, 913, "Selected workloads • not a live scheduling view", 16, grey)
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
        rect(x, y, width, 240, pink)
        label(x + 18, y + 28, k, pink)
        text(x + 18, y + 60, title, 26, white, 690)
        cols = 1 if width < NARROW_PANEL_MAX_WIDTH else 3
        for j, (icon, name, detail) in enumerate(items):
            a = x + 16 + j % cols * ((width - 28) // cols)
            b = y + 78 + j // cols * 51
            cw = (width - 38) // cols
            rect(a, b, cw, 46, "#344856", "#172530", 6)
            if icon:
                logo(a + 9, b + 8, icon, 30)
            else:
                label(a + 9, b + 28, "FS" if name == "NFS" else "AI", mint)
            text(a + 50, b + 20, name, 16, white, 670)
            text(a + 50, b + 37, detail, 14, grey)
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
        text(x + 15, 1295, title, 21, white, 680)
        wire(f"M{x + 30} 1334 h425", ice)
        for j, st in enumerate(stages):
            a = x + 14 + j * 157
            rect(a, 1314, 143, 41, ice, "#152633", 6)
            text(a + 8, 1340, st, 15)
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

    def head(x: float, y: float, k: str, v: str, c: str) -> None:
        label(x, y, k, c)
        text(x, y + 36, v, 27, white, 700)

    def bar(x: float, y: float, a: float, h: float, c: str) -> None:
        rect(x, y, a, h, c, c, 2)

    head(x, 54, "TECHNICAL CUTAWAYS   /   A—C", "Inside the platform", mint)
    rect(x, 146, 610, 359, gold)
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
        rect(x + 15, y, 579, 26, "#2b3c49", "#172430", 4)
        text(
            x + 25,
            y + 18,
            str(r["external_port"]) + " / " + r["protocol"].upper(),
            15,
            gold,
            500,
            mono=True,
        )
        text(
            x + 186,
            y + 18,
            str(r["destination_address"]) + ":" + str(r["destination_port"]),
            15,
            white,
            500,
            mono=True,
        )
        text(x + 403, y + 18, r["name"].removeprefix("socrat-"), 15)
    text(x + 20, 493, "Managed rules only • not a scan of open ports.", 15, grey)
    rect(x, 540, 610, 322, mint)
    head(x + 22, 574, "B  /  SOCRAT-0     •     GPU WORKER", "Inference engine", mint)
    rect(x + 22, 643, 164, 103, mint, "#18332f", 7)
    for xx in (x + 67, x + 142):
        w(f'<circle cx="{xx}" cy="692" r="29" fill="#0c1a21" stroke="{mint}"/>')
        for angle in range(0, 360, 60):
            w(
                f'<path d="M{xx} 686 q-13 -23 2 -19 q14 5 4 19z" transform="rotate({angle} {xx} 692)" fill="#48887c"/>'
            )
    for j in range(12):
        bar(x + 32 + j * 10, 747, 6, 6, gold)
    text(x + 211, 659, "Qwen3.8-27B-INT4", 22, white, 700)
    text(x + 211, 690, "1 NVIDIA GPU  /  bfloat16 compute", 17)
    text(x + 211, 716, "FP8 KV cache  /  114,688-token context", 17)
    text(x + 211, 742, "40 Gi model cache  /  local-path", 17)
    for j, (spec_label, spec_value) in enumerate(
        [("CPU", "2 → 8 cores"), ("MEMORY", "10 → 24 Gi"), ("SEQUENCES", "1 at a time")]
    ):
        rect(x + 21 + j * 194, 780, 183, 59, "#32514d")
        label(x + 32 + j * 194, 801, spec_label, mint)
        text(x + 32 + j * 194, 827, spec_value, 18)
    rect(x, 894, 610, 504, ice)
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
        rect(x + 20, y, 570, 39, ice, "#142733", 5)
        label(x + 33, y + 25, k, ice)
        text(x + 170, y + 25, path, 17)
    label(x + 22, 1123, "STATIC PV   /   SOCrat-5".upper(), ice)
    label(x + 492, 1123, "CAPACITY", ice)
    pv: list[tuple[str, str]] = [
        (
            str(cast("dict[str, object]", doc["metadata"])["name"]),
            str(
                cast(
                    "dict[str, object]",
                    cast("dict[str, object]", doc["spec"])["capacity"],
                )["storage"]
            ),
        )
        for f in sorted(Path("deploy/storage").glob("*socrat5.yaml"))
        for doc in cast("list[dict[str, object]]", list(yaml.safe_load_all(f.read_text())))
        if doc and doc.get("kind") == "PersistentVolume"
    ]
    for j, (k, v) in enumerate(pv):
        y = 1148 + j * 28
        bar(x + 23, y - 10, 4, 12, ice)
        text(x + 39, y, k, 16)
        text(x + 496, y, v, 16, ice, 650, mono=True)
    text(x + 22, 1390, "Declared capacity, not disk usage or backup coverage.", 16, grey)
    apps = collections.defaultdict(list)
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
        22,
        pink,
        600,
    )
    deck_cols: list[list[tuple[str, list[str], int]]] = [[] for _ in range(5)]
    height = [0] * 5
    for ns, group_items in sorted(apps.items(), key=lambda t: (-len(t[1]), t[0])):
        i = height.index(min(height))
        deck_rows: list[str] = []
        for app_name in sorted(group_items):
            if deck_rows and len(deck_rows[-1]) + len(app_name) < APP_ROW_JOIN_LIMIT:
                deck_rows[-1] += " · " + app_name
            else:
                deck_rows.append(app_name)
        h = 48 + len(deck_rows) * 23
        deck_cols[i].append((ns, deck_rows, h))
        height[i] += h + 9
    for i, col in enumerate(deck_cols):
        x = 40 + 436 * i
        y = 1585
        c = [pink, ice, mint, gold, cyan][i]
        for ns, deck_rows, h in col:
            rect(x, y, 416, h, "#384b5c")
            bar(x + 1, y + 12, 3, 20, c)
            text(x + 14, y + 27, ns, 19, c, 660)
            for j, row in enumerate(deck_rows):
                text(x + 14, y + 54 + 23 * j, row, 15)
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
