import json
from pathlib import Path
import runpy


def test_private_pair_never_claims_public_or_reads_secrets():
    root = Path(__file__).resolve().parents[1]
    m = runpy.run_path(
        str(root / "deploy/public-web/moscow-direct-pair-check/build.py")
    )
    cm, pod = m["render"]()["items"]
    spec = pod["spec"]
    container = spec["containers"][0]
    assert spec["hostNetwork"] and not spec["automountServiceAccountToken"]
    assert (
        spec["dnsPolicy"] == "ClusterFirstWithHostNet"
        and spec["activeDeadlineSeconds"] == 120
    )
    assert "ports" not in container and container["securityContext"][
        "capabilities"
    ] == {"drop": ["ALL"]}
    bindings = [
        v.split("=", 1)[1] for v in container["args"] if v.startswith("--entrypoints.")
    ]
    assert len(bindings) == len(set(bindings)) == 9
    assert set(bindings) == {
        "10.250.0.40:" + p
        for p in (
            "49543/tcp",
            "49580/tcp",
            "49553/tcp",
            "49583/tcp",
            "49584/tcp",
            "49543/udp",
            "49585/udp",
            "49586/udp",
        )
    } | {"127.0.0.1:49544/tcp"}
    sources = spec["volumes"][0]["projected"]["sources"]
    assert all(set(s) == {"configMap"} for s in sources)
    assert {s["configMap"]["name"] for s in sources} == {
        "moscow-local-sni",
        cm["metadata"]["name"],
    }
    routes = json.loads(cm["data"]["dedicated.yaml"])
    assert set(routes) == {"tcp", "udp"}
    for proto, ports in [("tcp", {32053, 32083, 32084}), ("udp", {443, 32085, 32086})]:
        services = routes[proto]["services"]
        assert {
            s["loadBalancer"]["servers"][0]["address"] for s in services.values()
        } == {"vpn-transit.vpn-transit.svc.cluster.local:" + str(p) for p in ports}
        assert set(routes[proto]["routers"]) == set(services)
