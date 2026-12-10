"""Compile one location-independent public replica from the reviewed app registry.

The fleet checks read the reviewed catalog, zone and repository root
through this module, so those are part of its import surface and are
listed in __all__ explicitly, satisfying strict
--no-implicit-reexport without an alias that PLC0414 rejects.
"""

import argparse
import ipaddress
import json
import runpy

import yaml

from ci.quality.public_web_catalog import CATALOG, ROOT, ZONE
from services.public_entry.tls_issuance import _mapping

__all__ = ["CATALOG", "ROOT", "ZONE"]

VALUES = ROOT / "charts/traefik-edge/values.yaml"
REPLICA_FIELDS = {"node", "publicIP"}
MAX_SERIAL = 2**32
MSG_REPLICA_INVENTORY_FIELDS = "Replica inventory may specify only node and publicIP"
MSG_EXPECTED_REPLICA_ADDRESS = "expected a textual or numeric replica address"
MSG_EXPECTED_UNSIGNED_SERIAL = "Expected an unsigned nonzero DNS serial"
MSG_MANAGED_OUTSIDE_ZONE = "Managed web host outside the authoritative zone"


def replica_values(
    catalog: dict[str, object], instance: dict[str, object], serial: int
) -> dict[str, object]:
    """Keep authority, mail and transport RRs; replace managed web A records only.

    The traefik-edge values path is read for the legacy controller
    migration checks only, and the baseline is pure offline: the
    live Knot publisher is never probed, written or invoked. The
    rendered zone below replaces managed web A records only, through
    the same offline rehearsal renderer.
    """
    if set(instance) != REPLICA_FIELDS:
        raise ValueError(MSG_REPLICA_INVENTORY_FIELDS)
    address_value = instance["publicIP"]
    if not isinstance(address_value, (str, int)):
        raise TypeError(MSG_EXPECTED_REPLICA_ADDRESS)
    address = str(ipaddress.IPv4Address(address_value))
    if not 0 < serial < MAX_SERIAL:
        raise ValueError(MSG_EXPECTED_UNSIGNED_SERIAL)
    hosts = _mapping(catalog["hosts"])
    publications: dict[str, list[str]] = {}
    for ns, names_value in hosts.items():
        names = _mapping(names_value)
        published = sorted(
            host for host, plan in names.items() if _mapping(plan).get("route", "web") == "web"
        )
        if published:
            publications[ns] = published
    managed: set[str] = set()
    for ns, published in publications.items():
        for host in published:
            dns = _mapping(_mapping(hosts[ns])[host])["dns"]
            if isinstance(dns, str) and dns == "managed":
                managed.add(host)
    if any(host != ZONE and not host.endswith("." + ZONE) for host in managed):
        raise ValueError(MSG_MANAGED_OUTSIDE_ZONE)
    owners = {"@" if host == ZONE else host.removesuffix("." + ZONE) for host in managed}
    home_up = True
    vps_up = True
    zone = runpy.run_path(str(ROOT / "ansible/scripts/public_dns_zone.py"))["render"](
        serial,
        home_up=home_up,
        vps_up=vps_up,
        web_answers=dict.fromkeys(owners, address),
    )
    return {"instance": instance, "publications": publications, "zoneFile": zone}


def main() -> None:
    """Print private-stage Helm values for one inventory entry; never change production."""
    catalog = yaml.safe_load(CATALOG.read_text())
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("replica", choices=catalog["replicas"])
    parser.add_argument("--serial", type=int, required=True)
    args = parser.parse_args()
    print(json.dumps(replica_values(catalog, catalog["replicas"][args.replica], args.serial)))


if __name__ == "__main__":
    main()
