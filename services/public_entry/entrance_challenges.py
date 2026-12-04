"""Compile the remaining HTTP-01 paths from the entrance inventory; never publish."""

import argparse
import copy
import hashlib
import re
import sys
import zlib
from collections import defaultdict

import yaml

from ci.quality.private_dns_fleet import ManifestDumper
from ci.quality.public_web_catalog import CATALOG, ROOT

PRIVATE = ROOT / "deploy/public-web/shared-candidate"
PILOT = {"alchemmist.xyz", "www.alchemmist.xyz", "monori.alchemmist.xyz"}
FRONT = "entrance-fleet-challenge"
SPACE = "traefik-edge"


def inventory():
    """Use only the namespace that owns each reviewed TLS source, not reader aliases."""
    sources = defaultdict(set)
    all_names = set()
    for ns, entries in yaml.safe_load(CATALOG.read_text())["hosts"].items():
        for host, plan in entries.items():
            if plan["dns"] != "managed" or host in PILOT:
                continue
            if not re.fullmatch(r"(?:[a-z0-9-]+\.)*alchemmist\.xyz", host):
                raise ValueError("foreign or unsafe managed name")
            all_names.add(host)
            if "tlsSourceName" in plan:
                sources[ns, plan["tlsSourceName"]].add(host)
    names = [h for group in sources.values() for h in group]
    if len(set(names)) != len(names) or set(names) != all_names:
        raise ValueError("missing or ambiguous TLS owner")
    return sources


def documents():
    """Reuse the wire-tested single-host contract; keep each virtual server literal."""
    hosts = sorted(h for group in inventory().values() for h in group)
    hashes = [str(zlib.adler32(h.encode())) for h in hosts]
    if len(set(hashes)) != len(hashes):
        raise ValueError("solver hash collision")
    template = (
        (PRIVATE / "monori-challenge-path.yaml")
        .read_text()
        .replace("entrance-monori-challenge", FRONT)
        .replace("namespace: monori", "namespace: " + SPACE)
        .replace("metadata.name: monori", "metadata.name: " + SPACE)
    )
    sol, incoming, access, cm, dep, svc, route = list(yaml.safe_load_all(template))
    conf = cm["data"]["nginx.conf"]
    prefix, sep, suffix = conf.partition("  server {\n    listen 8080;\n")
    if not sep or not suffix.endswith("}\n"):
        raise ValueError("unexpected bridge template")
    blocks = []
    services = []
    rules = []
    for host, domain in zip(hosts, hashes, strict=True):
        name = "entrance-solver-" + domain
        service = copy.deepcopy(sol)
        service["metadata"]["name"] = name
        service["spec"]["selector"]["acme.cert-manager.io/http-domain"] = domain
        services.append(service)
        blocks.append(
            (sep + suffix[:-2])
            .replace("monori.alchemmist.xyz", host)
            .replace("entrance-monori-solver", name)
        )
        rule = copy.deepcopy(route["spec"]["rules"][0])
        rule["host"] = host
        rules.append(rule)

    def cohort(selector):
        del selector["matchLabels"]["acme.cert-manager.io/http-domain"]
        selector["matchExpressions"] = [
            {
                "key": "acme.cert-manager.io/http-domain",
                "operator": "In",
                "values": hashes,
            }
        ]

    cohort(incoming["spec"]["podSelector"])
    incoming["metadata"]["name"] = "entrance-fleet-solver-bridge"
    cohort(access["spec"]["egress"][0]["to"][0]["podSelector"])
    cm["data"]["nginx.conf"] = prefix + "".join(blocks) + "}\n"
    dep["spec"]["template"]["metadata"]["annotations"] = {
        "homelab.alchemmist.xyz/config-sha256": hashlib.sha256(
            cm["data"]["nginx.conf"].encode()
        ).hexdigest()
    }
    route["spec"]["rules"] = rules
    return [*services, incoming, access, cm, dep, svc, route]


def certificates():
    """Keep the existing owner/SAN grouping, but never consume or replace old keys."""
    result = []
    for (ns, source), hosts in sorted(inventory().items()):
        name = (
            "entrance-" + hashlib.sha256((ns + "/" + source).encode()).hexdigest()[:16]
        )
        result.append(
            {
                "apiVersion": "cert-manager.io/v1",
                "kind": "Certificate",
                "metadata": {"name": name, "namespace": "public-entry-private"},
                "spec": {
                    "secretName": name + "-tls",
                    "dnsNames": sorted(hosts),
                    "issuerRef": {
                        "group": "cert-manager.io",
                        "kind": "ClusterIssuer",
                        "name": "letsencrypt-http01",
                    },
                    "privateKey": {
                        "algorithm": "ECDSA",
                        "size": 256,
                        "rotationPolicy": "Always",
                    },
                    "usages": ["digital signature", "server auth"],
                },
            }
        )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["paths", "certificates"])
    args = parser.parse_args()
    sys.stdout.write(
        yaml.dump_all(
            documents() if args.stage == "paths" else certificates(),
            Dumper=ManifestDumper,
            sort_keys=False,
            explicit_start=True,
        )
    )


if __name__ == "__main__":
    main()
