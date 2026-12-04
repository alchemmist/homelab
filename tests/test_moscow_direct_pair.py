import json
import runpy
from pathlib import Path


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


def test_helm_owner_matches_exercised_mesh_shape_and_public_fence():
    import yaml

    from ci.quality.charts import argocd_targets, render

    m = runpy.run_path(
        str(
            Path(__file__).resolve().parents[1]
            / "deploy/public-web/moscow-direct-pair-check/build.py"
        )
    )
    cm, pod = m["render"]()["items"]
    reference = json.loads(cm["data"]["dedicated.yaml"])
    t = next(t for t in argocd_targets()[0] if t["release"] == "traefik-moscow")

    def mode(value, **overrides):
        docs = render(
            {
                **t,
                "inline_values": {
                    **t["inline_values"],
                    "directOwner": value,
                    **overrides,
                },
            }
        )
        if docs is None:
            return None
        return {
            d["kind"]: d
            for d in docs
            if d["metadata"]["name"]
            in ("moscow-direct-dedicated", "moscow-direct-owner")
        }

    assert mode("disabled") == {}
    for value in ("parked", "mesh", "public"):
        d = mode(value)
        assert yaml.safe_load(d["ConfigMap"]["data"]["dedicated.yaml"]) == reference
        deploy = d["Deployment"]["spec"]
        spec = deploy["template"]["spec"]
        c = spec["containers"][0]
        assert (
            spec["hostNetwork"]
            and not spec["automountServiceAccountToken"]
            and deploy["strategy"] == {"type": "Recreate"}
        )
        assert deploy["replicas"] == (0 if value == "parked" else 1)
        assert "ports" not in c
        sockets = {s for s in c["args"] if s.startswith("--entrypoints.")}
        want = {
            s
            for s in pod["spec"]["containers"][0]["args"]
            if s.startswith("--entrypoints.")
        }
        if value in ("public", "parked"):
            want = {"--entrypoints.websecure.address=127.0.0.1:49544/tcp"} | {
                f"--entrypoints.{name}.address=91.189.82.238:{public}/{proto}"
                for name, (proto, _, public) in m["PORTS"].items()
            }
        assert sockets == want
    parked = mode("parked")["Deployment"]["spec"]
    live = mode("public")["Deployment"]["spec"]
    assert {**parked, "replicas": 1} == live
    c = live["template"]["spec"]["containers"][0]
    assert (
        c["command"] == ["/run/vpn-direct-gate"]
        and c["securityContext"]["allowPrivilegeEscalation"] is False
    )
    assert set(c["securityContext"]["capabilities"]["add"]) == {
        "SETUID",
        "SETGID",
        "NET_BIND_SERVICE",
    }
    assert mode("public", publicHostPorts=True) is None


def test_effective_moscow_public_owner_is_exclusive():
    from ci.quality.charts import argocd_targets, render

    targets = argocd_targets()[0]
    docs = [
        d
        for t in targets
        if t["release"] in ("vpn-transit", "traefik-moscow")
        for d in render(t)
        if d["kind"] == "Deployment"
    ]
    by = {d["metadata"]["name"]: d["spec"] for d in docs}
    legacy = by["vpn-transit"]
    direct = by["moscow-direct-owner"]
    private = by["traefik-moscow"]
    assert not any(
        "hostPort" in p
        for c in private["template"]["spec"]["containers"]
        for p in c.get("ports", [])
    )
    assert direct["replicas"] == 1 and legacy["replicas"] == 0
    assert direct["template"]["spec"]["containers"][0]["command"] == [
        "/run/vpn-direct-gate"
    ]
