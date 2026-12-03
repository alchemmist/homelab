"""Compile one complete private web candidate and the three corresponding DNS zones."""

import argparse
import json
import re
from pathlib import Path

import yaml

from ci.quality.public_web import CATALOG, replica_values
from services.public_entry import native_bundle as bundle


def compile_fleet(archive: Path, serial: int) -> dict:
    """Never select routes per site. Keep fixture TLS assumptions out of live charts."""
    catalog = yaml.safe_load(CATALOG.read_text())
    graph = bundle.compose(
        [
            bundle.render(),
            bundle.authentik_fixture.render(),
            bundle.netbird_fixture.render(),
            bundle.socrat_home_fixture.render(),
            bundle.n8n_fixture.render(),
            bundle.litellm_fixture.render(),
            bundle.bot_routes(),
            bundle.argocd_archive.render(archive),
            bundle.harbor_fixture.render(source_strict=False),
        ]
    )
    graph = bundle.rustfs_private.extend(graph, catalog)
    # Production leafs use Traefik system roots, never the rehearsal trust file.
    auth = graph["http"]["middlewares"]["rustfs-local-auth"]["forwardAuth"]
    if auth.pop("tls") != {"ca": "/fixture/tls.crt"}:
        raise ValueError("unexpected RustFS trust policy")
    hosts = {
        host
        for entries in catalog["hosts"].values()
        for host, plan in entries.items()
        if plan.get("route", "web") == "web"
    }
    routed = set()
    for router in graph["http"]["routers"].values():
        match = re.match(r"^Host\(`([^`]+)`\)(?: && |$)", router["rule"])
        if not match or router["entryPoints"] != ["websecure"] or router["tls"] != {}:
            raise ValueError("unscoped fleet route")
        routed.add(match[1])
    if routed != hosts or set(catalog["replicas"]) != {"home", "nl", "moscow"}:
        raise ValueError(f"fleet inventory mismatch: {sorted(routed ^ hosts)}")
    return {
        "privateCandidateOnly": True,
        "sharedDynamicConfig": graph,
        "replicas": {
            site: replica_values(catalog, instance, serial)
            for site, instance in catalog["replicas"].items()
        },
    }


def main() -> None:
    """Write a complete artifact only after all pinned owners pass."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--argo-archive", type=Path, required=True)
    parser.add_argument("--serial", type=int, required=True)
    args = parser.parse_args()
    print(json.dumps(compile_fleet(args.argo_archive, args.serial), sort_keys=True))


if __name__ == "__main__":
    main()
