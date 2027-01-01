"""Compile reviewed native HTTP owners for private file-provider rehearsals only.

MULTI and PINS hold full deterministic Git/Helm render digests, including
workloads, auth configuration, Services and Ingresses; never derive new
pins from cluster discovery. The per-pin digest history and its measured
deltas live in docs/quality/native-bundle-pin-digests.md.
"""

import argparse
import hashlib
import importlib
import json
import sys
from pathlib import Path
from typing import cast

import yaml

from ci.quality import closed_socrat_bot_paths as bot_owner
from ci.quality.closed_root_owners import CATALOG, owner_render
from ci.quality.closed_status_owner import owner_objects
from ci.quality.common import command
from ci.quality.native_values import rancher_public_values
from ci.quality.public_web_catalog import ROOT
from services.public_entry import (
    argocd_archive,
    authentik_fixture,
    evidence_alias,
    harbor_fixture,
    litellm_fixture,
    n8n_fixture,
    netbird_fixture,
    rustfs_private,
    socrat_home_fixture,
)
from services.public_entry.route_bundle import Sections, compose
from services.public_entry.route_cli import ADAPTERS

MULTI = {
    "grafana": "25c014d8c55018f5bf1153a1f463f9d02a3c12cade790cd6f1e4bcb119b98cba",
}
PINS = {
    "openhands": "98be30206797eb58a004fae941a4a8c6caf0a416a17837aa0c67f099a947a419",
    "spi-triage": "dabccb3736b10d1c9a316e128d7935989e350111d09a5dc4b7a532f06f757107",
    "grafana": "51f516e4852992cc34adabb4801a6d3ce733b2d29fc2ffdffd35ee8b11f3e5b3",
    "rancher": "4ff364e20d92e5ff237b144100eefb9da034349ed6fe90ead2d4a30f82837f31",
    "grafana-mcp": "2930ef66c220f26fc85b21df95136da71512f1ee8826e0206fe4db4377e6cddf",
    "syncthing": "6f1516c31ae6e051ff1d821bdfd587e915f0f7cfe2c31fa7ab652b63e5d557e0",
    "cats": "d186471096f17ed57e9c5b656c26a9659c1e1cc24f3d59619f3e607f6ae5659c",
    "open-webui": "222727d4d0fa051a19af81d6a1c416be3b44cfb2e0167939922e64c29c9993b1",
    "searxng": "61ace82b9edb1d80bef64255fc46b9178df04b6ab03e6dfd6241b0de0f9a6ef6",
    "schoolbot": "65f54105f2a2c9af5d8d6fa160ad4fbd053593fa38074cafb639b56b8a52c1f3",
}
TARGETS = {
    "openhands": (
        "identity",
        4180,
        {"openhands.socrat.alchemmist.xyz": "openhands-oidc-tls"},
    ),
    "spi-triage": ("automation", 8080, {"spi.socrat.alchemmist.xyz": "spi-queue-tls"}),
    "grafana": (
        "identity",
        80,
        {"grafana.socrat.alchemmist.xyz": "public-web-grafana-tls"},
    ),
    "rancher": (
        "cattle-system",
        80,
        {"rancher.socrat.alchemmist.xyz": "public-web-rancher-tls"},
    ),
    "grafana-mcp": (
        "cattle-monitoring-system",
        8000,
        {"grafana-mcp.socrat.alchemmist.xyz": "public-web-grafana-mcp-tls"},
    ),
    "syncthing": (
        "syncthing",
        80,
        {
            "sync.socrat.alchemmist.xyz": "public-web-syncthing-browser-oidc-tls",
        },
    ),
    "cats": ("cats", 80, {"cats.alchemmist.xyz": "cats-tls"}),
    "open-webui": (
        "llm",
        8080,
        {
            "chat.alchemmist.xyz": "open-webui-tls",
            "llm.socrat.alchemmist.xyz": "public-web-webui-alias-tls",
        },
    ),
    "searxng": ("llm", 8080, {"search.socrat.alchemmist.xyz": "public-web-search-tls"}),
    "schoolbot": ("schoolbot", 80, {"inform.sch1357.ru": "schoolbot-tls"}),
}
DRIFT = "unreviewed native HTTP owner"


def manifests(owner: str) -> "list[dict[str, object]]":
    """Use only the exact independently specified Application inputs."""
    if owner == "rancher":
        values = rancher_public_values(ROOT)
        args = [
            "helm",
            "template",
            "rancher-public-entry",
            str(ROOT / "deploy/platform/rancher/public-entry"),
            "-n",
            "cattle-system",
            "-f",
            "-",
        ]
        rendered = command(args, stdin=json.dumps(values)).stdout
        return cast("list[dict[str, object]]", list(yaml.safe_load_all(rendered)))

    namespace = "openhands" if owner == "openhands" else TARGETS[owner][0]
    path = f"charts/{owner}"
    app = cast(
        "dict[str, object]",
        yaml.safe_load((ROOT / f"deploy/argocd/apps/{owner}.yaml").read_text())["spec"],
    )
    files = (
        [f"../../deploy/{owner}/values.yaml"]
        if owner in {"cats", "schoolbot", "spi-triage", "openhands"}
        else []
    )
    expected = {
        "repoURL": "https://github.com/alchemmist/homelab.git",
        "targetRevision": "main",
        "path": path,
        "helm": {
            "releaseName": owner,
            "parameters": [],
            **({"valueFiles": files} if files else {}),
        },
    }
    release = owner
    valid_source = app.get("source") == expected and "sources" not in app
    if owner in MULTI:
        namespace = "cattle-monitoring-system"
        path = f"deploy/platform/{owner}/public-entry"
        release = f"{owner}-public-entry"
        files = []
        sources = json.dumps(app.get("sources"), sort_keys=True, separators=(",", ":")).encode()
        valid_source = "source" not in app and hashlib.sha256(sources).hexdigest() == MULTI[owner]
    if not valid_source or app.get("destination") != {
        "server": "https://kubernetes.default.svc",
        "namespace": namespace,
    }:
        raise ValueError(DRIFT)
    args = ["helm", "template", release, str(ROOT / path), "-n", namespace]
    for value in files:
        args.extend(["-f", str(ROOT / path / value)])
    return cast("list[dict[str, object]]", list(yaml.safe_load_all(command(args).stdout)))


def fragment(
    owner: str, docs: "list[dict[str, object]]", catalog: "dict[str, object]"
) -> "dict[str, object]":
    """Emit fixed root routes only; the private WebUI cert and gateway are not inputs."""
    ns, port, hosts = TARGETS[owner]
    digest = hashlib.sha256(
        json.dumps(docs, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    if digest != PINS[owner]:
        raise ValueError(DRIFT)
    routers: dict[str, object] = {}
    services: dict[str, object] = {}
    for host, pin in hosts.items():
        dns = "external" if owner == "schoolbot" else "managed"
        site_hosts = cast("dict[str, object]", cast("dict[str, object]", catalog["hosts"])[ns])
        if site_hosts.get(host) != {"dns": dns, "tlsSourceName": pin}:
            raise ValueError(DRIFT)
        rule = f"Host(`{host}`) && PathPrefix(`/`)"
        service = {"openhands": "openhands-oidc", "spi-triage": "spi-queue-ui"}.get(owner, owner)
        if owner in MULTI or owner == "rancher":
            service = f"public-web-{owner}-proxy"
        if owner == "syncthing":
            service = "syncthing-browser-oidc"
        if owner == "grafana-mcp":
            rule = f"Host(`{host}`) && (Path(`/mcp`) || PathPrefix(`/mcp/`))"
        services[service] = {
            "loadBalancer": {
                "passHostHeader": True,
                "servers": [{"url": f"http://{service}.{ns}.svc.cluster.local:{port}"}],
            }
        }
        routers[host.replace(".", "-")] = {
            "entryPoints": ["websecure"],
            "tls": {},
            "rule": rule,
            "priority": 160 if owner == "spi-triage" else len(rule.encode()),
            "service": service,
        }
        if owner in {"openhands", "spi-triage"} or host == "sync.socrat.alchemmist.xyz":
            cast("dict[str, object]", routers[host.replace(".", "-")])["observability"] = {
                "accessLogs": False,
                "tracing": False,
            }
    return {"http": {"routers": routers, "services": services}}


def render() -> "dict[str, Sections]":
    """Build the complete supported set before writing anything.

    The www adapter validates both exact source Ingress paths; only this
    combined private graph opts into apex, so the standalone adapter stays
    narrow.
    """
    catalog = cast("dict[str, object]", yaml.safe_load(CATALOG.read_text()))
    pieces = [fragment(owner, manifests(owner), catalog) for owner in PINS]
    pieces.append(evidence_alias.render(catalog))
    for owner, adapter in ADAPTERS.items():
        module = importlib.import_module(f"services.public_entry.routes.{adapter}")
        docs = owner_objects() if owner == "status" else owner_render(owner=owner)
        compiled = module.compile_route(docs, catalog)
        if owner == "blog":
            blog_hosts = cast(
                "dict[str, object]", cast("dict[str, object]", catalog["hosts"])["blog"]
            )
            if blog_hosts.get("alchemmist.xyz") != {
                "dns": "managed",
                "tlsSourceName": "blog-tls",
            }:
                raise ValueError(DRIFT)
            rule = "Host(`alchemmist.xyz`) && PathPrefix(`/`)"
            compiled["http"]["routers"]["blog-apex"] = {
                **compiled["http"]["routers"]["blog-www"],
                "rule": rule,
                "priority": len(rule.encode()),
            }
        pieces.append(compiled)
    return compose(pieces)


def bot_routes() -> "dict[str, object]":
    """Rebind only the reviewed literal-prefix bot graph, never a catch-all root."""
    docs = bot_owner.render()
    digest = hashlib.sha256(
        json.dumps(docs, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    if digest != "12ab3d8eee3cfab7806724cbb53e033ce4607e36c57f20e37904338b70d943a0":
        raise ValueError(DRIFT)
    graph = bot_owner.fixture(docs, yaml.safe_load(CATALOG.read_text()), strict=False)
    http = cast("dict[str, object]", graph["http"])
    for router in cast("dict[str, object]", http["routers"]).values():
        cast("dict[str, object]", router).update(entryPoints=["websecure"], tls={})
    return graph


def main(argv: list[str] | None = None) -> int:
    """Keep the split-provider rehearsal explicit; never fetch an archive or publish."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--argo-archive", type=Path)
    parser.add_argument("--harbor-prefix-mode", choices=["literal"])
    parser.add_argument("--bot-prefix-mode", choices=["literal"])
    parser.add_argument("--n8n-prefix-mode", choices=["literal"])
    parser.add_argument("--netbird-prefix-mode", choices=["literal"])
    parser.add_argument("--portal-prefix-mode", choices=["literal"])
    parser.add_argument("--litellm-prefix-mode", choices=["literal"])
    parser.add_argument(
        "--fixture-local-rustfs",
        action="store_true",
        help="requires fixture-only loopback HTTPS/443 and disposable CA",
    )
    parser.add_argument("--fixture-observed-authentik", action="store_true")
    args = parser.parse_args(argv)
    fragments: list[object] = [render()]
    if args.fixture_observed_authentik:
        fragments.append(authentik_fixture.render())
    if args.netbird_prefix_mode == "literal":
        fragments.append(netbird_fixture.render())
    if args.portal_prefix_mode == "literal":
        fragments.append(socrat_home_fixture.render())
    if args.n8n_prefix_mode == "literal":
        fragments.append(n8n_fixture.render())
    if args.litellm_prefix_mode == "literal":
        fragments.append(litellm_fixture.render())
    if args.bot_prefix_mode == "literal":
        fragments.append(bot_routes())
    if args.argo_archive is not None:
        fragments.append(argocd_archive.render(args.argo_archive))
    if args.harbor_prefix_mode == "literal":
        fragments.append(harbor_fixture.render(source_strict=False))
    graph: object = compose(fragments)
    if args.fixture_local_rustfs:
        graph = rustfs_private.extend(
            cast("dict[str, object]", graph),
            cast("dict[str, object]", yaml.safe_load(CATALOG.read_text())),
        )
    sys.stdout.write(yaml.safe_dump(graph))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
