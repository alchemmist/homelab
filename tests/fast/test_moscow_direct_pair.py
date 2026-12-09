"""Guards for the moscow direct pair owner fence and rendered shape."""

import json
import runpy
from pathlib import Path
from typing import cast


def _g(value: object) -> dict[str, object]:
    """Narrow one rendered manifest fragment to its mapping."""
    return cast("dict[str, object]", value)


def _l(value: object) -> list[object]:
    """Narrow one rendered manifest fragment to its list."""
    return cast("list[object]", value)


ACTIVE_DEADLINE_SECONDS = 120
EXPECTED_ENTRYPOINT_COUNT = 9


def test_private_pair_never_claims_public_or_reads_secrets() -> None:
    root = Path(__file__).resolve().parents[2]
    m = runpy.run_path(str(root / "deploy/public-web/moscow-direct-pair-check/build.py"))
    cm, pod = m["render"]()["items"]
    spec = pod["spec"]
    container = spec["containers"][0]
    assert spec["hostNetwork"]
    assert not spec["automountServiceAccountToken"]
    assert spec["dnsPolicy"] == "ClusterFirstWithHostNet"
    assert spec["activeDeadlineSeconds"] == ACTIVE_DEADLINE_SECONDS
    assert "ports" not in container
    assert container["securityContext"]["capabilities"] == {"drop": ["ALL"]}
    bindings = [v.split("=", 1)[1] for v in container["args"] if v.startswith("--entrypoints.")]
    assert len(bindings) == len(set(bindings))
    assert len(bindings) == EXPECTED_ENTRYPOINT_COUNT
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
        assert {s["loadBalancer"]["servers"][0]["address"] for s in services.values()} == {
            f"vpn-transit.vpn-transit.svc.cluster.local{'.' if p in (32085, 32086) else ''}:{p}"
            for p in ports
        }
        assert set(routes[proto]["routers"]) == set(services)


def test_helm_owner_matches_exercised_mesh_shape_and_public_fence() -> None:
    import yaml

    from ci.quality.charts import argocd_targets, render

    m = runpy.run_path(
        str(
            Path(__file__).resolve().parents[2]
            / "deploy/public-web/moscow-direct-pair-check/build.py"
        )
    )
    cm, pod = m["render"]()["items"]
    reference = json.loads(cm["data"]["dedicated.yaml"])
    t = next(t for t in argocd_targets()[0] if t["release"] == "traefik-moscow")

    def mode(value: str, **overrides: object) -> dict[str, object] | None:
        """Render the reviewed owner with one directOwner value applied."""
        base = t["inline_values"]
        docs = render(
            {
                **t,
                "inline_values": {
                    **base,
                    "directOwner": value,
                    **overrides,
                },
            }
        )
        if docs is None:
            return None
        return {
            cast("str", d["kind"]): d
            for d in docs
            if _g(d["metadata"])["name"] in ("moscow-direct-dedicated", "moscow-direct-owner")
        }

    assert mode("disabled") == {}
    for value in ("parked", "mesh", "public"):
        d = mode(value)
        assert d is not None
        doc = cast("str", _g(_g(d["ConfigMap"])["data"])["dedicated.yaml"])
        assert yaml.safe_load(doc) == reference
        deploy = _g(d["Deployment"])["spec"]
        spec = _g(_g(deploy)["template"])["spec"]
        c = _l(_g(spec)["containers"])[0]
        assert _g(spec)["hostNetwork"]
        assert not _g(spec)["automountServiceAccountToken"]
        assert _g(deploy)["strategy"] == {"type": "Recreate"}
        assert _g(deploy)["replicas"] == (0 if value == "parked" else 1)
        cm = _g(c)
        assert "ports" not in cm
        args = cast("list[str]", cm["args"])
        sockets = {s for s in args if s.startswith("--entrypoints.")}
        want = {s for s in pod["spec"]["containers"][0]["args"] if s.startswith("--entrypoints.")}
        if value in ("public", "parked"):
            want = {"--entrypoints.websecure.address=127.0.0.1:49544/tcp"} | {
                f"--entrypoints.{name}.address=91.189.82.238:{public}/{proto}"
                for name, (proto, _, public) in m["PORTS"].items()
            }
        assert sockets == want
    parked_render = mode("parked")
    live_render = mode("public")
    assert parked_render is not None
    assert live_render is not None
    parked = _g(_g(parked_render["Deployment"])["spec"])
    live = _g(_g(live_render["Deployment"])["spec"])
    assert {**parked, "replicas": 1} == live
    c = _l(_g(_g(live["template"])["spec"])["containers"])[0]
    assert _g(c)["command"] == ["/run/vpn-direct-gate"]
    guard = _g(_g(c)["securityContext"])
    assert guard["allowPrivilegeEscalation"] is False
    added = cast("list[str]", _g(_g(guard)["capabilities"])["add"])
    assert set(added) == {
        "SETUID",
        "SETGID",
        "NET_BIND_SERVICE",
    }
    assert mode("public", publicHostPorts=True) is None


def test_effective_moscow_public_owner_is_exclusive() -> None:
    from ci.quality.charts import argocd_targets, render

    targets = argocd_targets()[0]
    docs: list[dict[str, object]] = []
    for target in targets:
        if target["release"] not in ("vpn-transit", "traefik-moscow"):
            continue
        rendered = render(target)
        if rendered is None:
            continue
        docs.extend(d for d in rendered if d["kind"] == "Deployment")
    by = {_g(d["metadata"])["name"]: d["spec"] for d in docs}
    legacy = by["vpn-transit"]
    direct = by["moscow-direct-owner"]
    private = by["traefik-moscow"]
    assert not any(
        "hostPort" in p
        for c in _l(_g(_g(_g(private)["template"])["spec"])["containers"])
        for p in cast("list[dict[str, object]]", _g(c).get("ports", []))
    )
    assert _g(direct)["replicas"] == 1
    assert _g(legacy)["replicas"] == 0
    container = _l(_g(_g(_g(direct)["template"])["spec"])["containers"])[0]
    assert _g(container)["command"] == ["/run/vpn-direct-gate"]
