"""Compile one complete private web candidate and the three corresponding DNS zones."""

import argparse
import json
import re
import sys
from pathlib import Path
from typing import cast

import yaml

from ci.quality.public_web import CATALOG, replica_values
from services.public_entry import (
    argocd_archive,
    authentik_fixture,
    harbor_fixture,
    litellm_fixture,
    n8n_fixture,
    netbird_fixture,
    rustfs_private,
    socrat_home_fixture,
)
from services.public_entry.native_bundle import bot_routes, render
from services.public_entry.route_bundle import compose


def compile_fleet(archive: Path, serial: int) -> "dict[str, object]":
    """Never select routes per site. Keep fixture TLS assumptions out of live charts.

    Production leafs use Traefik system roots, never the
    rehearsal trust file.
    """
    catalog = yaml.safe_load(CATALOG.read_text())
    sections = compose(
        [
            render(),
            authentik_fixture.render(),
            netbird_fixture.render(),
            socrat_home_fixture.render(),
            n8n_fixture.render(),
            litellm_fixture.render(),
            bot_routes(),
            argocd_archive.render(archive),
            harbor_fixture.render(source_strict=False),
        ]
    )
    graph = rustfs_private.extend(cast("dict[str, object]", sections), catalog)
    http = cast("dict[str, object]", graph["http"])
    middlewares = cast("dict[str, object]", http["middlewares"])
    rustfs_local_auth = cast("dict[str, object]", middlewares["rustfs-local-auth"])
    auth = cast("dict[str, dict[str, object]]", rustfs_local_auth["forwardAuth"])
    if auth.pop("tls") != {"ca": "/fixture/tls.crt"}:
        failure = "unexpected RustFS trust policy"
        raise ValueError(failure)
    hosts = {
        host
        for entries in catalog["hosts"].values()
        for host, plan in entries.items()
        if plan.get("route", "web") == "web"
    }
    routed = set()
    routers = cast("dict[str, object]", http["routers"])
    for router in routers.values():
        config = cast("dict[str, object]", router)
        match = re.match(r"^Host\(`([^`]+)`\)(?: && |$)", cast("str", config["rule"]))
        if not match or config["entryPoints"] != ["websecure"] or config["tls"] != {}:
            failure = "unscoped fleet route"
            raise ValueError(failure)
        routed.add(match[1])
    if routed != hosts or set(catalog["replicas"]) != {"home", "nl", "moscow"}:
        failure = f"fleet inventory mismatch: {sorted(routed ^ hosts)}"
        raise ValueError(failure)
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
    fleet = json.dumps(compile_fleet(args.argo_archive, args.serial), sort_keys=True)
    sys.stdout.write(fleet + "\n")


if __name__ == "__main__":
    main()
