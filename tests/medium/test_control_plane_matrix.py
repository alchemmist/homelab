"""Check documented failure domains against the configured mesh, without connecting to hosts."""

import json
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
GUIDE = ROOT / "docs/platform/kubernetes/control-plane-failure-matrix.md"
NODES = "012345"
VOTERS = "024"
APIS = "015"
PAIRS = {"".join(pair) for pair in combinations(NODES, 2)}


def _rows() -> dict[str, list[str]]:
    rows = {}
    for line in GUIDE.read_text().splitlines():
        if line.startswith("| ") and not line.startswith("| ---"):
            name, *fields = (cell.strip() for cell in line.strip("|").split("|"))
            assert name not in rows
            rows[name] = fields
    return rows


def _dependencies() -> dict[str, set[str]]:
    """Derive relay edges from the inventory, including node 1's local TCP transport."""
    config = yaml.safe_load((ROOT / "ansible/inventory/group_vars/Socrat/cluster.yml").read_text())
    hosts = config["wg_socrat_nodes"]
    routes = config["wg_socrat_peer_endpoint_overrides"]
    moscow = hosts["socrat-4"]["endpoint"].split(":")[0]
    home = hosts["socrat-0"]["address"]
    assert config["wg_tcp_client_address"] == moscow
    assert routes["socrat-1"]["socrat-2"] == "127.0.0.1:51840"
    relay = json.loads((ROOT / "deploy/vpn-hardening/moscow-management.json").read_text())
    assert {row["port"]: row["settings"]["rewriteAddress"] for row in relay["inbounds"]} == {
        51832: hosts["socrat-2"]["address"],
        51840: hosts["socrat-2"]["address"],
    }
    deps: dict[str, set[str]] = {"4": {"12"}, "0": set()}
    for source, targets in routes.items():
        for dest, endpoint in targets.items():
            pair = "".join(sorted((source.removeprefix("socrat-"), dest.removeprefix("socrat-"))))
            if endpoint == f"{moscow}:51832":
                deps["4"].add(pair)
            if endpoint.startswith(f"{home}:"):
                deps["0"].add(pair)
    return deps


def test_transport_inventory() -> None:
    rows = _rows()
    deps = _dependencies()
    assert set(rows["4 management relay and onward 4-2 path"][0].split()) == deps["4"]
    assert set(rows["0 peer relays"][0].split()) == deps["0"]
    assert set(rows["—"][0].split()) == PAIRS - deps["4"] - deps["0"]


@dataclass(frozen=True)
class Fault:
    """Remove only the stated components, without assuming further cascading failures."""

    hosts: str = ""
    voters: str = ""
    apis: str = ""
    broken: tuple[str, ...] = ()
    client: bool = True


def _expected(fault: Fault, deps: dict[str, set[str]]) -> list[str]:
    links = PAIRS.difference(fault.broken)
    if "24" in fault.broken:
        links.difference_update(deps["4"])
    for host in fault.hosts:
        links.difference_update(deps.get(host, set()))
    voters = set(VOTERS).difference(fault.hosts, fault.voters)
    pairs = sorted(pair for pair in links if set(pair) <= voters)
    participants = set("".join(pairs))
    candidates = "".join(
        api
        for api in APIS
        if api not in fault.hosts + fault.apis
        and (
            api in participants
            or any("".join(sorted((api, voter))) in links for voter in participants)
        )
    )
    pinned = "possible" if "0" in candidates and fault.client else "blocked"
    return [" ".join(pairs) or "—", candidates or "—", pinned]


def test_control_plane_matrix() -> None:
    rows = _rows()
    deps = _dependencies()
    cases = {
        "Baseline": Fault(),
        **{f"Host {node}": Fault(hosts=node) for node in NODES},
        "Voter 4 process only": Fault(voters="4"),
        "Slow voter 2 excluded": Fault(voters="2"),
        "Moscow to NL transport lost": Fault(broken=("24",)),
        "One-way 0 to 2 loss": Fault(broken=("02",)),
        "Voter 4 stopped and 02 impaired": Fault(voters="4", broken=("02",)),
        "External voters isolated together": Fault(
            broken=("02", "04", "12", "14", "23", "25", "34", "45")
        ),
        "HOME loss": Fault(hosts="0135"),
        "APIs 0 and 1 unavailable": Fault(apis="01"),
        "Operator path lost": Fault(client=False),
    }
    assert (
        set(rows).difference(
            {
                "Scenario",
                "Additional dependency",
                "4 management relay and onward 4-2 path",
                "0 peer relays",
                "—",
            }
        )
        == cases.keys()
    )
    for scenario, fault in cases.items():
        assert rows[scenario][:3] == _expected(fault, deps), scenario
