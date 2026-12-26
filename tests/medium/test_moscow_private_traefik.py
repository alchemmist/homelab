"""Render both Moscow Applications together without touching the cluster."""

from pathlib import Path
from typing import cast
from zlib import adler32

import yaml

from ci.quality.charts import RenderTarget, argocd_targets, render

TRAEFIK_HEALTH_PORT = 19090
PUBLIC_BINDING_COUNT = 8
BARE_OVERRIDES: dict[str, object] = {"values": [], "inline_values": {}, "parameters": []}


def merge(base: RenderTarget, **fields: object) -> RenderTarget:
    """Overlay named render fields onto a target without typed-dict expansion."""
    return cast("RenderTarget", {**base, **fields})


def rendered(target: RenderTarget) -> list[dict[str, object]]:
    """Render one target, refusing to silently collapse a failed template run."""
    docs = render(target)
    assert docs is not None
    return docs


def _child(holder: dict[str, object], key: str) -> dict[str, object]:
    return cast("dict[str, object]", holder[key])


def _kids(holder: dict[str, object], key: str) -> list[dict[str, object]]:
    return cast("list[dict[str, object]]", holder[key])


def _spec(doc: dict[str, object]) -> dict[str, object]:
    return _child(doc, "spec")


def _inline(target: RenderTarget) -> dict[str, object]:
    return target.get("inline_values", {})


def _check_gated_owner(backend: list[dict[str, object]], relay: RenderTarget) -> dict[str, object]:
    """Return the gated relay Deployment that the rehearsal must not alter."""
    baseline = rendered(merge(relay, values=[], inline_values={}, parameters=[]))
    assert len(baseline) == 1
    (legacy,) = baseline
    assert (legacy["kind"], _child(legacy, "metadata")["name"]) == ("Deployment", "vpn-transit")
    assert _child(_child(_spec(legacy), "template"), "spec")["hostNetwork"] is True
    matching = [
        d
        for d in backend
        if d["kind"] == legacy["kind"]
        and _child(d, "metadata")["namespace"] == _child(legacy, "metadata")["namespace"]
        and _child(d, "metadata")["name"] == _child(legacy, "metadata")["name"]
    ]
    gated_values: dict[str, object] = {"warmReturnGate": True, "localWebDestination": True}
    gated = [
        d
        for d in rendered(merge(relay, values=[], inline_values=gated_values))
        if d["kind"] == "Deployment"
    ]
    assert matching == gated
    assert len(gated) == 1
    command = _child(_spec(matching[0]), "template")
    gate_pod = _child(command, "spec")
    (gate_container,) = _kids(gate_pod, "containers")
    assert _command(gate_container) == ["/run/relay-gate"]
    return legacy


def _command(container: dict[str, object]) -> list[str]:
    return cast("list[str]", container["command"])


def _check_moscow_deployment(
    docs: list[dict[str, object]],
) -> tuple[dict[str, object], dict[str, object], list[str]]:
    (deployment,) = [d for d in docs if d["kind"] == "Deployment"]
    template = _child(_spec(deployment), "template")
    pod = _child(template, "spec")
    assert pod["nodeSelector"] == {"kubernetes.io/hostname": "socrat-4"}
    assert not pod["hostNetwork"]
    (container,) = _kids(pod, "containers")
    declared_ports = cast("list[dict[str, object]]", container.get("ports", []))
    assert all("hostPort" not in p for p in declared_ports)
    health = next(p for p in _kids(container, "ports") if p["name"] == "health")
    assert health["containerPort"] == TRAEFIK_HEALTH_PORT
    assert _child(_child(container, "readinessProbe"), "httpGet")["port"] == "health"
    assert _child(_child(container, "livenessProbe"), "httpGet")["port"] == "health"
    args = cast("list[str]", container["args"])
    assert not any(
        "http3" in a or "ingressendpoint" in a or "insecureskipverify" in a.lower() for a in args
    )
    assert {arg for arg in args if ".asdefault=" in arg} == {
        "--entrypoints.web.asdefault=true",
        "--entrypoints.websecure.asdefault=true",
    }
    assert "--entrypoints.websecure.http.tls=true" in args
    assert "--providers.kubernetesingress.namespaces=blog" in args
    assert "--providers.kubernetescrd.namespaces=vpn-transit" in args
    return template, container, args


def _check_roles(docs: list[dict[str, object]]) -> None:
    roles = [d for d in docs if d["kind"] == "Role"]
    assert {cast("str", _child(d, "metadata")["namespace"]) for d in roles} == {
        "blog",
        "vpn-transit",
    }
    for role in roles:
        for rule in _kids(role, "rules"):
            assert set(cast("list[str]", rule["verbs"])) <= {"get", "list", "watch"}


def _check_monori_tcp_config(docs: list[dict[str, object]]) -> None:
    (config,) = [d for d in docs if d["kind"] == "ConfigMap"]
    monori_text = cast("str", _child(config, "data")["monori.yaml"])
    tcp = _child(cast("dict[str, object]", yaml.safe_load(monori_text)), "tcp")
    cat = yaml.safe_load(
        (Path(__file__).resolve().parents[2] / "deploy/public-web/entrances.yaml").read_text()
    )
    hosts = {
        h
        for entries in cat["hosts"].values()
        for h, row in entries.items()
        if row["dns"] == "managed"
    }
    rules = {f"HostSNI(`{host}`)" for host in hosts} | {cat["kosmWildcardSNIRule"]}
    routers = _child(tcp, "routers")
    assert routers.pop("managed-web") == {
        "entryPoints": ["sharedweb"],
        "tls": {"passthrough": True},
        "service": "local-monori",
        "rule": " || ".join(sorted(rules)),
    }
    assert routers.pop("vpn-sni") == {
        "entryPoints": ["sharedweb"],
        "tls": {"passthrough": True},
        "service": "private-vpn",
        "rule": "HostSNI(`vpn.alchemmist.xyz`)",
    }
    assert routers == {
        "local-monori": {
            "rule": "HostSNI(`monori.alchemmist.xyz`)",
            "entryPoints": ["websecure"],
            "tls": {"passthrough": True},
            "service": "local-monori",
        }
    }
    local_monori = _child(_child(tcp, "services"), "local-monori")
    assert _child(local_monori, "loadBalancer")["servers"] == [
        {"address": "local-entrance.public-entry-private.svc.cluster.local.:443"}
    ]


def _check_relay_evidence(
    backend: list[dict[str, object]], moscow: RenderTarget, svc: dict[str, object]
) -> tuple[dict[str, object], set[object]]:
    (relay_policy,) = [_spec(d) for d in backend if d["kind"] == "NetworkPolicy"]
    (peer,) = _kids(_kids(relay_policy, "ingress")[0], "from")
    match_labels = _child(_child(peer, "namespaceSelector"), "matchLabels")
    assert match_labels["kubernetes.io/metadata.name"] == moscow["namespace"]
    assert _child(peer, "podSelector")["matchLabels"] == svc["selector"]
    (relay_service,) = [d for d in backend if d["kind"] == "Service"]
    sockets: set[object] = {
        (p["protocol"], p["port"]) for p in _kids(_spec(relay_service), "ports")
    }
    assert {(p.get("protocol", "TCP"), p["port"]) for p in _kids(svc, "ports")} == sockets
    return relay_service, sockets


def _check_routed_sockets(
    docs: list[dict[str, object]],
    relay_service: dict[str, object],
    svc: dict[str, object],
    sockets: set[object],
    args: list[str],
) -> None:
    relay_meta = _child(relay_service, "metadata")
    routed: set[object] = set()
    for d in docs:
        if d["kind"] not in {"IngressRouteTCP", "IngressRouteUDP"}:
            continue
        meta = _child(d, "metadata")
        assert meta["namespace"] == relay_meta["namespace"]
        assert _child(meta, "annotations")["kubernetes.io/ingress.class"] == "traefik-moscow"
        assert _child(meta, "labels")["homelab.alchemmist.xyz/moscow-rehearsal"] == "true"
        spec = _spec(d)
        (route,) = _kids(spec, "routes")
        (dest,) = _kids(route, "services")
        assert dest["name"] == relay_meta["name"]
        assert dest["nativeLB"]
        kind = d["kind"]
        assert isinstance(kind, str)
        proto = kind[-3:]
        relay_ports = _kids(_spec(relay_service), "ports")
        (backend_port,) = [p for p in relay_ports if p["name"] == dest["port"]]
        assert backend_port["protocol"] == proto
        port = backend_port["port"]
        (frontend,) = [
            p for p in _kids(svc, "ports") if (p.get("protocol", "TCP"), p["port"]) == (proto, port)
        ]
        (entry,) = _kids(spec, "entryPoints")
        assert f"--entrypoints.{entry}.address=:{frontend['targetPort']}/{proto.lower()}" in args
        assert (proto, port) not in routed
        routed.add((proto, port))
        if (proto, port) == ("TCP", 443):
            assert route["match"] == "HostSNI(`vpn.alchemmist.xyz`)"
            assert spec["tls"] == {"passthrough": True}
            assert spec["entryPoints"] == ["websecure"]
        else:
            assert spec["entryPoints"] == [f"{proto.lower()}-{port}"]
            assert "tls" not in spec
            assert "middlewares" not in route
            if proto == "TCP":
                assert route["match"] == "HostSNI(`*`)"
    assert routed == sockets - {("TCP", 80)}


def test_moscow_private_rehearsal() -> None:
    """Check the effective opt-ins, fallback defaults, isolation and the entire VPN path.

    No values files, valuesObject or --set parameters are used:
    bare chart defaults are exercised.
    """
    targets, _ = argocd_targets()
    (moscow,) = [t for t in targets if t["release"] == "traefik-moscow"]
    (relay,) = [t for t in targets if t["release"] == "vpn-transit"]
    assert render(merge(moscow, **BARE_OVERRIDES)) == []
    docs = rendered(merge(moscow, inline_values={**_inline(moscow), "directOwner": "disabled"}))
    backend = rendered(merge(relay, inline_values={**_inline(relay), "legacyPortOwner": "serving"}))
    assert docs
    assert backend
    _check_gated_owner(backend, relay)
    template, _container, args = _check_moscow_deployment(docs)
    _check_roles(docs)
    _check_monori_tcp_config(docs)
    (svc,) = [_spec(d) for d in docs if d["kind"] == "Service"]
    assert svc["type"] == "ClusterIP"
    assert svc["selector"] == _child(template, "metadata")["labels"]
    relay_service, sockets = _check_relay_evidence(backend, moscow, svc)
    _check_routed_sockets(docs, relay_service, svc, sockets, args)


def test_blog_ingress_uses_its_existing_tls_secret() -> None:
    """Render the backend Application: an entrypoint default certificate is not enough."""
    targets, _ = argocd_targets()
    (blog,) = [t for t in targets if t["release"] == "blog"]
    (ingress,) = [d for d in rendered(blog) if d["kind"] == "Ingress"]
    spec = _spec(ingress)
    assert _child(ingress, "metadata")["namespace"] == "blog"
    assert spec["ingressClassName"] == "traefik"
    hosts = {rule["host"] for rule in _kids(spec, "rules")}
    assert hosts == {"alchemmist.xyz", "www.alchemmist.xyz"}
    (tls,) = _kids(spec, "tls")
    assert set(cast("list[str]", tls["hosts"])) == hosts
    assert tls["secretName"] == "blog-tls"


def test_candidate_public_bindings_are_the_only_render_change() -> None:
    """The dormant handoff must publish exactly the data ports, never health."""
    targets, _ = argocd_targets()
    (target,) = [t for t in targets if t["release"] == "traefik-moscow"]
    disabled = merge(target, inline_values={**_inline(target), "directOwner": "disabled"})
    baseline = rendered(disabled)
    published = merge(disabled, inline_values={**_inline(disabled), "publicHostPorts": True})
    candidate = rendered(published)
    assert baseline
    assert candidate
    (dep,) = [o for o in candidate if o["kind"] == "Deployment"]
    (container,) = _kids(_child(_child(_spec(dep), "template"), "spec"), "containers")
    ports = _kids(container, "ports")
    public = [p for p in ports if "hostPort" in p]
    catalog = Path(__file__).resolve().parents[2] / "deploy/public-web/entrances.yaml"
    ip = yaml.safe_load(catalog.read_text())["replicas"]["moscow"]["publicIP"]
    expected = {
        ("TCP", 80, 8080),
        ("TCP", 443, 10443),
        ("UDP", 443, 8443),
        ("TCP", 32053, 32053),
        ("TCP", 32083, 32083),
        ("TCP", 32084, 32084),
        ("UDP", 32085, 32085),
        ("UDP", 32086, 32086),
    }
    assert len(public) == len(expected)
    assert all(p["hostIP"] == ip for p in public)
    assert {(p["protocol"], p["hostPort"], p["containerPort"]) for p in public} == expected
    ports[:] = [p for p in ports if "hostPort" not in p]
    assert candidate == baseline


def test_http_witness_only_adds_one_peer_and_one_port() -> None:
    """The witness cannot implicitly expose health, HTTPS, or UDP."""
    targets, _ = argocd_targets()
    (target,) = [t for t in targets if t["release"] == "traefik-moscow"]
    flags: dict[str, object] = {"rehearsal": True, "publicHostPorts": True}
    baseline = rendered(merge(target, inline_values=flags))
    candidate = rendered(merge(target, inline_values={**flags, "httpWitnessCIDR": "192.0.2.2/32"}))
    assert baseline
    assert candidate
    (policy,) = [o for o in candidate if o["kind"] == "NetworkPolicy"]
    assert _kids(_spec(policy), "ingress").pop() == {
        "from": [{"ipBlock": {"cidr": "192.0.2.2/32"}}],
        "ports": [{"protocol": "TCP", "port": 8080}],
    }
    assert candidate == baseline


def test_effective_application_handoff_and_return_preserve_private_workloads() -> None:
    """The safe gap has neither public owner, not zero private relay replicas."""
    targets, _ = argocd_targets()
    (edge,) = [t for t in targets if t["release"] == "traefik-moscow"]
    (relay,) = [t for t in targets if t["release"] == "vpn-transit"]
    edge = merge(edge, inline_values={**_inline(edge), "directOwner": "disabled"})
    relay = merge(relay, inline_values={**_inline(relay), "legacyPortOwner": "serving"})
    baseline = rendered(edge) + rendered(relay)
    previous: list[dict[str, object]] | None = None
    for parked, public in (
        (False, False),
        (True, False),
        (True, True),
        (True, False),
        (False, False),
    ):
        docs = rendered(
            merge(
                merge(
                    edge,
                    inline_values={
                        **_inline(edge),
                        "publicHostPorts": public,
                        "httpWitnessCIDR": "",
                    },
                ),
                release=edge["release"],
            )
        ) + rendered(
            merge(
                relay,
                inline_values={
                    **_inline(relay),
                    "legacyPortOwner": "parked" if parked else "serving",
                },
            )
        )
        deployments = {
            cast("str", _child(d, "metadata")["name"]): _spec(d)
            for d in docs
            if d["kind"] == "Deployment"
        }
        old = deployments["vpn-transit"]
        private = deployments["vpn-transit-rehearsal"]
        candidate = deployments["traefik-moscow"]
        assert _child(_child(old, "template"), "spec")["hostNetwork"]
        assert old["replicas"] == int(not parked)
        assert private["replicas"] == candidate["replicas"] == 1
        assert not _child(_child(private, "template"), "spec").get("hostNetwork")
        shuttle_spec = _child(_child(candidate, "template"), "spec")
        (shuttle_container,) = _kids(shuttle_spec, "containers")
        ports = _kids(shuttle_container, "ports")
        bindings = [p for p in ports if p.get("hostPort")]
        assert len(bindings) == (PUBLIC_BINDING_COUNT if public else 0)
        if old["replicas"]:
            assert not bindings
        if previous is not None:
            assert len(docs) == len(previous)
            delta = [a for a, b in zip(docs, previous, strict=True) if a != b]
            assert len(delta) == 1
            assert delta[0]["kind"] == "Deployment"
        previous = docs
    assert previous == baseline


def test_public_ingress_only_allows_bound_data_ports() -> None:
    targets, _ = argocd_targets()
    edge = next(t for t in targets if t["release"] == "traefik-moscow")
    options = {
        **_inline(edge),
        "directOwner": "disabled",
        "publicHostPorts": True,
    }
    before = rendered(merge(edge, inline_values=options))
    after = rendered(merge(edge, inline_values={**options, "publicDataIngress": True}))
    policy = next(obj for obj in after if obj["kind"] == "NetworkPolicy")
    admitted = _kids(_spec(policy), "ingress").pop()
    assert admitted["from"] == [{"ipBlock": {"cidr": "0.0.0.0/0"}}]
    ports = _kids(
        _kids(
            _child(
                _child(
                    _spec(next(obj for obj in after if obj["kind"] == "Deployment")), "template"
                ),
                "spec",
            ),
            "containers",
        )[0],
        "ports",
    )
    assert {(p["protocol"], p["port"]) for p in _kids(admitted, "ports")} == {
        (p["protocol"], p["containerPort"]) for p in ports if "hostPort" in p
    }
    assert after == before


def test_compute_http01_is_opt_in_and_solver_only() -> None:
    """The optional Moscow challenge must not alter any existing HTTP or TLS route."""
    targets, _ = argocd_targets()
    target = next(t for t in targets if t["release"] == "traefik-moscow")
    enabled = merge(target, inline_values={**_inline(target), "computeHttp01": True})
    baseline = rendered(merge(target, inline_values={**_inline(target), "computeHttp01": False}))
    candidate = rendered(enabled)
    (original,) = [d for d in baseline if _child(d, "metadata")["name"] == "moscow-local-sni"]
    (modified,) = [d for d in candidate if _child(d, "metadata")["name"] == "moscow-local-sni"]
    data = _child(modified, "data")
    graph = yaml.safe_load(str(data["monori.yaml"]))
    expected = yaml.safe_load(str(_child(original, "data")["monori.yaml"]))
    for section in ("routers", "services"):
        assert "compute-http01" not in expected["http"][section]
    host = "compute.socrat.alchemmist.xyz"
    expected["http"]["routers"]["compute-http01"] = {
        "rule": (
            f"Host(`{host}`) && Method(`GET`) && "
            "PathRegexp(`^/[.]well-known/acme-challenge/[A-Za-z0-9_-]{22,128}$`)"
        ),
        "entryPoints": ["web"],
        "priority": 100,
        "service": "compute-http01",
    }
    edge = Path("deploy/platform/socrat-compute-api/edge")
    service = yaml.safe_load((edge / "solver-service.yaml").read_text())
    policy = yaml.safe_load((edge / "solver-policy.yaml").read_text())
    domain = service["spec"]["selector"]["acme.cert-manager.io/http-domain"]
    assert domain == str(adler32(host.encode()))
    assert service["spec"]["selector"] == policy["spec"]["podSelector"]["matchLabels"]
    assert service["spec"]["type"] == "ClusterIP"
    assert service["spec"]["ports"] == [
        {"name": "http01", "protocol": "TCP", "port": 8089, "targetPort": 8089}
    ]
    bridge = list(yaml.safe_load_all((edge / "challenge-bridge.yaml").read_text()))
    meta = next(doc["metadata"] for doc in bridge if doc["kind"] == "Service")
    assert meta == {"name": "compute-challenge", "namespace": "traefik-edge"}
    url = f"http://{meta['name']}.{meta['namespace']}.svc.cluster.local:8089"
    expected["http"]["services"]["compute-http01"] = {
        "loadBalancer": {"passHostHeader": True, "servers": [{"url": url}]}
    }
    data["monori.yaml"] = _child(original, "data")["monori.yaml"]
    assert graph == expected
    assert candidate == baseline
