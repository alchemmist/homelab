"""Render both Moscow Applications together without touching the cluster."""

from ci.quality.charts import argocd_targets, render


def test_moscow_private_rehearsal() -> None:
    """Check the effective opt-ins, fallback defaults, isolation and the entire VPN path."""
    targets, _ = argocd_targets()
    (moscow,) = [t for t in targets if t["release"] == "traefik-moscow"]
    (relay,) = [t for t in targets if t["release"] == "vpn-transit"]
    # No values files, valuesObject or --set parameters: exercise bare chart defaults.
    no_overrides = {"values": [], "inline_values": {}, "parameters": []}
    assert render({**moscow, **no_overrides}) == []
    docs = render(
        {
            **moscow,
            "inline_values": {**moscow["inline_values"], "directOwner": "disabled"},
        }
    )
    backend = render(
        {
            **relay,
            "inline_values": {**relay["inline_values"], "legacyPortOwner": "serving"},
        }
    )
    assert docs and backend
    baseline = render({**relay, **no_overrides})
    assert baseline and len(baseline) == 1
    (legacy,) = baseline
    assert (legacy["kind"], legacy["metadata"]["name"]) == ("Deployment", "vpn-transit")
    assert legacy["spec"]["template"]["spec"]["hostNetwork"] is True
    matching = [
        d
        for d in backend
        if d["kind"] == legacy["kind"]
        and d["metadata"]["namespace"] == legacy["metadata"]["namespace"]
        and d["metadata"]["name"] == legacy["metadata"]["name"]
    ]
    # Rehearsal must not alter the single public owner; compare with the
    # same production gate enabled, without any rehearsal resources.
    gated = [
        d
        for d in render(
            {
                **relay,
                **no_overrides,
                "inline_values": {"warmReturnGate": True, "localWebDestination": True},
            }
        )
        if d["kind"] == "Deployment"
    ]
    assert matching == gated and len(gated) == 1
    assert matching[0]["spec"]["template"]["spec"]["containers"][0]["command"] == [
        "/run/relay-gate"
    ]
    (deployment,) = [d for d in docs if d["kind"] == "Deployment"]
    template = deployment["spec"]["template"]
    pod = template["spec"]
    assert pod["nodeSelector"] == {"kubernetes.io/hostname": "socrat-4"}
    assert not pod["hostNetwork"]
    (container,) = pod["containers"]
    assert all("hostPort" not in p for p in container.get("ports", []))
    health = next(p for p in container["ports"] if p["name"] == "health")
    assert health["containerPort"] == 19090
    assert container["readinessProbe"]["httpGet"]["port"] == "health"
    assert container["livenessProbe"]["httpGet"]["port"] == "health"
    args = container["args"]
    assert not any(
        "http3" in a or "ingressendpoint" in a or "insecureskipverify" in a.lower()
        for a in args
    )
    assert {arg for arg in args if ".asdefault=" in arg} == {
        "--entrypoints.web.asdefault=true",
        "--entrypoints.websecure.asdefault=true",
    }
    assert "--entrypoints.websecure.http.tls=true" in args
    assert "--providers.kubernetesingress.namespaces=blog" in args
    assert "--providers.kubernetescrd.namespaces=vpn-transit" in args
    roles = [d for d in docs if d["kind"] == "Role"]
    assert {d["metadata"]["namespace"] for d in roles} == {"blog", "vpn-transit"}
    for role in roles:
        assert all(set(r["verbs"]) <= {"get", "list", "watch"} for r in role["rules"])
    # Only the CRD-provider namespace may read TLS material; the blog Ingress
    # provider keeps its own secret (blog-tls) out of this release's reach.
    secret_roles = {
        d["metadata"]["namespace"]
        for d in roles
        if any("secrets" in r["resources"] for r in d["rules"])
    }
    assert secret_roles == {"vpn-transit"}
    import yaml

    (cm,) = [d for d in docs if d["kind"] == "ConfigMap"]
    tcp = yaml.safe_load(cm["data"]["monori.yaml"])["tcp"]
    from pathlib import Path

    cat = yaml.safe_load(
        (
            Path(__file__).resolve().parents[1] / "deploy/public-web/entrances.yaml"
        ).read_text()
    )
    hosts = {
        h
        for entries in cat["hosts"].values()
        for h, row in entries.items()
        if row["dns"] == "managed"
    }
    assert tcp["routers"].pop("managed-web") == {
        "entryPoints": ["sharedweb"],
        "tls": {"passthrough": True},
        "service": "local-monori",
        "rule": " || ".join(sorted(f"HostSNI(`{h}`)" for h in hosts)),
    }
    assert tcp["routers"].pop("vpn-sni") == {
        "entryPoints": ["sharedweb"],
        "tls": {"passthrough": True},
        "service": "private-vpn",
        "rule": "HostSNI(`vpn.alchemmist.xyz`)",
    }
    assert tcp["routers"] == {
        "local-monori": {
            "rule": "HostSNI(`monori.alchemmist.xyz`)",
            "entryPoints": ["websecure"],
            "tls": {"passthrough": True},
            "service": "local-monori",
        }
    }
    assert tcp["services"]["local-monori"]["loadBalancer"]["servers"] == [
        {"address": "local-entrance.public-entry-private.svc.cluster.local.:443"}
    ]
    (svc,) = [d["spec"] for d in docs if d["kind"] == "Service"]
    assert (
        svc["type"] == "ClusterIP" and svc["selector"] == template["metadata"]["labels"]
    )
    (relay_policy,) = [d["spec"] for d in backend if d["kind"] == "NetworkPolicy"]
    (peer,) = relay_policy["ingress"][0]["from"]
    assert (
        peer["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"]
        == moscow["namespace"]
    )
    assert peer["podSelector"]["matchLabels"] == svc["selector"]
    (relay_service,) = [d for d in backend if d["kind"] == "Service"]
    sockets = {(p["protocol"], p["port"]) for p in relay_service["spec"]["ports"]}
    assert {(p.get("protocol", "TCP"), p["port"]) for p in svc["ports"]} == sockets
    routed = set()
    for d in docs:
        if d["kind"] not in {"IngressRouteTCP", "IngressRouteUDP"}:
            continue
        assert d["metadata"]["namespace"] == relay_service["metadata"]["namespace"]
        assert (
            d["metadata"]["annotations"]["kubernetes.io/ingress.class"]
            == "traefik-moscow"
        )
        assert (
            d["metadata"]["labels"]["homelab.alchemmist.xyz/moscow-rehearsal"] == "true"
        )
        (route,) = d["spec"]["routes"]
        (dest,) = route["services"]
        assert dest["name"] == relay_service["metadata"]["name"] and dest["nativeLB"]
        proto = d["kind"][-3:]
        (backend_port,) = [
            p for p in relay_service["spec"]["ports"] if p["name"] == dest["port"]
        ]
        assert backend_port["protocol"] == proto
        port = backend_port["port"]
        (frontend,) = [
            p
            for p in svc["ports"]
            if (p.get("protocol", "TCP"), p["port"]) == (proto, port)
        ]
        (entry,) = d["spec"]["entryPoints"]
        assert (
            f"--entrypoints.{entry}.address=:{frontend['targetPort']}/{proto.lower()}"
            in args
        )
        assert (proto, port) not in routed
        routed.add((proto, port))
        if (proto, port) == ("TCP", 443):
            assert route["match"] == "HostSNI(`vpn.alchemmist.xyz`)"
            assert d["spec"]["tls"] == {"passthrough": True}
            assert d["spec"]["entryPoints"] == ["websecure"]
        else:
            assert d["spec"]["entryPoints"] == [f"{proto.lower()}-{port}"]
            assert "tls" not in d["spec"] and "middlewares" not in route
            if proto == "TCP":
                assert route["match"] == "HostSNI(`*`)"
    assert routed == sockets - {("TCP", 80)}


def test_blog_ingress_uses_its_existing_tls_secret() -> None:
    """Render the backend Application: an entrypoint default certificate is not enough."""
    targets, _ = argocd_targets()
    (blog,) = [t for t in targets if t["release"] == "blog"]
    (ingress,) = [d for d in render(blog) if d["kind"] == "Ingress"]
    spec = ingress["spec"]
    assert ingress["metadata"]["namespace"] == "blog"
    assert spec["ingressClassName"] == "traefik"
    hosts = {rule["host"] for rule in spec["rules"]}
    assert hosts == {"alchemmist.xyz", "www.alchemmist.xyz"}
    (tls,) = spec["tls"]
    assert set(tls["hosts"]) == hosts and tls["secretName"] == "blog-tls"


def test_candidate_public_bindings_are_the_only_render_change() -> None:
    """The dormant handoff must publish exactly the data ports, never health."""
    from pathlib import Path

    import yaml

    targets, _ = argocd_targets()
    (target,) = [t for t in targets if t["release"] == "traefik-moscow"]
    target = {
        **target,
        "inline_values": {**target["inline_values"], "directOwner": "disabled"},
    }
    baseline = render(target)
    candidate = render(
        {
            **target,
            "inline_values": {**target["inline_values"], "publicHostPorts": True},
        }
    )
    assert baseline and candidate
    (dep,) = [o for o in candidate if o["kind"] == "Deployment"]
    (container,) = dep["spec"]["template"]["spec"]["containers"]
    ports = container["ports"]
    public = [p for p in ports if "hostPort" in p]
    catalog = Path(__file__).resolve().parents[1] / "deploy/public-web/entrances.yaml"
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
    assert {
        (p["protocol"], p["hostPort"], p["containerPort"]) for p in public
    } == expected
    ports[:] = [p for p in ports if "hostPort" not in p]
    assert candidate == baseline


def test_http_witness_only_adds_one_peer_and_one_port() -> None:
    """The witness cannot implicitly expose health, HTTPS, or UDP."""
    targets, _ = argocd_targets()
    (target,) = [t for t in targets if t["release"] == "traefik-moscow"]
    flags = {"rehearsal": True, "publicHostPorts": True}
    baseline = render({**target, "inline_values": flags})
    candidate = render(
        {**target, "inline_values": {**flags, "httpWitnessCIDR": "192.0.2.2/32"}}
    )
    assert baseline and candidate
    (policy,) = [o for o in candidate if o["kind"] == "NetworkPolicy"]
    assert policy["spec"]["ingress"].pop() == {
        "from": [{"ipBlock": {"cidr": "192.0.2.2/32"}}],
        "ports": [{"protocol": "TCP", "port": 8080}],
    }
    assert candidate == baseline


def test_effective_application_handoff_and_return_preserve_private_workloads() -> None:
    """The safe gap has neither public owner, not zero private relay replicas."""
    targets, _ = argocd_targets()
    (edge,) = [t for t in targets if t["release"] == "traefik-moscow"]
    (relay,) = [t for t in targets if t["release"] == "vpn-transit"]
    edge = {
        **edge,
        "inline_values": {**edge["inline_values"], "directOwner": "disabled"},
    }
    relay = {
        **relay,
        "inline_values": {**relay["inline_values"], "legacyPortOwner": "serving"},
    }
    baseline = render(edge) + render(relay)
    previous = None
    for parked, public in (
        (False, False),
        (True, False),
        (True, True),
        (True, False),
        (False, False),
    ):
        docs = render(
            {
                **edge,
                "inline_values": {
                    **edge["inline_values"],
                    "publicHostPorts": public,
                    "httpWitnessCIDR": "",
                },
            }
        ) + render(
            {
                **relay,
                "inline_values": {
                    **relay["inline_values"],
                    "legacyPortOwner": "parked" if parked else "serving",
                },
            }
        )
        deployments = {
            d["metadata"]["name"]: d["spec"] for d in docs if d["kind"] == "Deployment"
        }
        old = deployments["vpn-transit"]
        private = deployments["vpn-transit-rehearsal"]
        candidate = deployments["traefik-moscow"]
        assert old["template"]["spec"]["hostNetwork"] and old["replicas"] == int(
            not parked
        )
        assert private["replicas"] == candidate["replicas"] == 1
        assert not private["template"]["spec"].get("hostNetwork")
        ports = candidate["template"]["spec"]["containers"][0]["ports"]
        bindings = [p for p in ports if p.get("hostPort")]
        assert len(bindings) == (8 if public else 0)
        assert not (old["replicas"] and bindings)
        if previous is not None:
            assert len(docs) == len(previous)
            delta = [a for a, b in zip(docs, previous, strict=True) if a != b]
            assert len(delta) == 1 and delta[0]["kind"] == "Deployment"
        previous = docs
    assert previous == baseline


def test_public_ingress_only_allows_bound_data_ports():
    targets, _ = argocd_targets()
    edge = next(t for t in targets if t["release"] == "traefik-moscow")
    options = {
        **edge["inline_values"],
        "directOwner": "disabled",
        "publicHostPorts": True,
    }
    before = render({**edge, "inline_values": options})
    after = render({**edge, "inline_values": {**options, "publicDataIngress": True}})
    policy = next(obj for obj in after if obj["kind"] == "NetworkPolicy")
    admitted = policy["spec"]["ingress"].pop()
    assert admitted["from"] == [{"ipBlock": {"cidr": "0.0.0.0/0"}}]
    ports = next(obj for obj in after if obj["kind"] == "Deployment")["spec"][
        "template"
    ]["spec"]["containers"][0]["ports"]
    assert {(p["protocol"], p["port"]) for p in admitted["ports"]} == {
        (p["protocol"], p["containerPort"]) for p in ports if "hostPort" in p
    }
    assert after == before
