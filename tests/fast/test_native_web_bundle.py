"""Private compiler pins full owner renders; a valid single path cannot admit drift."""

from copy import deepcopy

import pytest
import yaml

from services.public_entry import native_bundle as bundle


@pytest.mark.parametrize("owner", sorted(bundle.PINS))
def test_exact_owner_and_alias_set(owner: str) -> None:
    catalog = yaml.safe_load(bundle.CATALOG.read_text())
    docs = bundle.manifests(owner)
    fragment = bundle.fragment(owner, docs, catalog)["http"]
    ns, _, hosts = bundle.TARGETS[owner]
    assert len(fragment["routers"]) == len(hosts)
    for host in hosts:
        route = fragment["routers"][host.replace(".", "-")]
        assert route["tls"] == {} and route["entryPoints"] == ["websecure"]
        path = (
            "(Path(`/mcp`) || PathPrefix(`/mcp/`))"
            if owner == "grafana-mcp"
            else "PathPrefix(`/`)"
        )
        assert route["rule"] == f"Host(`{host}`) && {path}"
        if owner in {"grafana", "rancher"}:
            assert route["service"] == f"public-web-{owner}-proxy"
        if owner in {"spi-triage", "openhands"}:
            assert route["observability"] == {"accessLogs": False, "tracing": False}
            assert route["service"] == (
                "spi-queue-ui" if owner == "spi-triage" else "openhands-oidc"
            )
            assert route["priority"] == (
                160 if owner == "spi-triage" else len(route["rule"].encode())
            )
        if host == "sync.socrat.alchemmist.xyz":
            assert route["service"] == "syncthing-browser-oidc"
            assert route["observability"] == {"accessLogs": False, "tracing": False}
        elif owner == "syncthing":
            assert route["service"] == "public-web-syncthing-" + host.split(".")[0]
    drift = deepcopy(docs)
    next(obj for obj in drift if obj["kind"] == "Ingress")["metadata"]["annotations"][
        "traefik.ingress.kubernetes.io/router.middlewares"
    ] = "different@file"
    with pytest.raises(ValueError, match=bundle.DRIFT):
        bundle.fragment(owner, drift, catalog)
    catalog["hosts"][ns][next(iter(hosts))]["tlsSourceName"] = "foreign"
    with pytest.raises(ValueError, match=bundle.DRIFT):
        bundle.fragment(owner, docs, catalog)


def test_invalid_optional_archive_never_emits_partial_bundle(tmp_path, capsys) -> None:
    archive = tmp_path / "foreign.tgz"
    archive.write_bytes(b"not the pinned chart")
    with pytest.raises(ValueError, match="unreviewed Argo chart archive"):
        bundle.main(["--harbor-prefix-mode", "literal", "--argo-archive", str(archive)])
    assert capsys.readouterr().out == ""


def test_bot_root_does_not_absorb_other_paths() -> None:
    routes = bundle.bot_routes()["http"]["routers"]
    assert len(routes) == len(bundle.bot_owner.PATHS)
    assert routes["bot-root"]["rule"].endswith("Path(`/`)")
    assert all(
        r["tls"] == {} and r["entryPoints"] == ["websecure"] for r in routes.values()
    )


def test_litellm_keeps_branding_exclusive_to_primary(monkeypatch) -> None:
    owner = bundle.litellm_fixture
    graph = owner.render()["http"]
    rs = graph["routers"]
    assert (
        rs["litellm-branding"]["rule"]
        == "Host(`llm.alchemmist.xyz`) && PathPrefix(`/branding/`)"
    )
    assert rs["litellm-branding"]["priority"] > rs["litellm-primary"]["priority"]
    assert rs["litellm-branding"]["service"] == "litellm-branding"
    assert (
        rs["litellm-alias"]["service"] == rs["litellm-primary"]["service"] == "litellm"
    )
    monkeypatch.setitem(owner.APPS, "litellm-infra", "0" * 64)
    with pytest.raises(ValueError, match=owner.DRIFT):
        owner.render()


def test_n8n_internal_deny_is_not_general_provider_access() -> None:
    graph = bundle.n8n_fixture.render()
    bundle.compose([graph])
    routers = graph["http"]["routers"]
    deny = routers["n8n-password-deny"]
    assert deny["priority"] == 300 and deny["service"] == "noop@internal"
    assert sum(r["priority"] == 200 for r in routers.values()) == 9
    for key, value in [
        ("priority", 301),
        ("rule", "PathPrefix(`/`)"),
        ("service", "api@internal"),
    ]:
        changed = deepcopy(graph)
        changed["http"]["routers"]["n8n-password-deny"][key] = value
        with pytest.raises(ValueError, match="invalid or unresolved"):
            bundle.compose([changed])


def test_evidence_alias_does_not_publish_console_or_s3() -> None:
    owner = bundle.evidence_alias
    catalog = yaml.safe_load(bundle.CATALOG.read_text())
    graph = owner.render(catalog)["http"]
    (router,) = graph["routers"].values()
    assert router["rule"] == f"Host(`{owner.HOST}`) && PathPrefix(`/`)"
    assert router["priority"] == 150
    (service,) = graph["services"].values()
    assert service["loadBalancer"]["servers"] == [
        {"url": "http://rustfs-gateway.identity.svc.cluster.local:8080"}
    ]
    del catalog["hosts"]["identity"][owner.CANONICAL]
    with pytest.raises(ValueError, match=owner.DRIFT):
        owner.render(catalog)


def test_combined_blog_names_share_only_the_reviewed_backend() -> None:
    routers = bundle.render()["http"]["routers"]
    for key, host in [
        ("blog-apex", "alchemmist.xyz"),
        ("blog-www", "www.alchemmist.xyz"),
    ]:
        assert routers[key]["rule"] == f"Host(`{host}`) && PathPrefix(`/`)"
        assert routers[key]["service"] == "blog-native"


def test_portal_and_public_reader_cannot_fall_back_to_direct_object_store(
    monkeypatch,
) -> None:
    owner = bundle.socrat_home_fixture
    http = owner.render()["http"]
    portal, reader = (
        http["routers"][f"socrat-home-{name}"] for name in ("portal", "reader")
    )
    assert portal["rule"] == f"Host(`{owner.HOST}`) && PathPrefix(`/`)"
    assert reader["rule"] == f"Host(`{owner.HOST}`) && PathPrefix(`/public/`)"
    assert reader["priority"] == 155 > portal["priority"]
    assert http["services"][reader["service"]]["loadBalancer"]["servers"] == [
        {"url": "http://rustfs-public-reader.identity.svc.cluster.local:80"}
    ]

    def reject() -> None:
        raise ValueError("reader drift")

    monkeypatch.setattr(owner, "verify_rustfs_owner", reject)
    with pytest.raises(ValueError, match="reader drift"):
        owner.render()


def test_netbird_preserves_h2c_and_exact_relay_priority() -> None:
    owner = bundle.netbird_fixture
    http = owner.render()["http"]
    rs = http["routers"]
    assert all(f"Host(`{owner.HOST}`)" in r["rule"] for r in rs.values())
    for i in (0, 1):
        grpc = rs[f"netbird-grpc-{i}"]
        assert grpc["priority"] == 200
        assert http["services"][grpc["service"]]["loadBalancer"]["servers"] == [
            {"url": "h2c://netbird-edge-forwarder-grpc.identity.svc.cluster.local:8082"}
        ]
    exact, prefix = rs["netbird-relay-home-0"], rs["netbird-http-1"]
    assert exact["rule"].endswith("Path(`/relay`)") and prefix["rule"].endswith(
        "PathPrefix(`/relay`)"
    )
    assert (
        exact["priority"] > prefix["priority"] and exact["service"] != prefix["service"]
    )
    assert "netbird-relay-vps" not in http["services"]


def test_rustfs_fixture_is_an_indivisible_private_auth_graph() -> None:
    owner = bundle.rustfs_private
    catalog = yaml.safe_load(bundle.CATALOG.read_text())
    graph = bundle.render()
    http = owner.extend(graph, catalog)["http"]
    root = http["routers"]["rustfs-canonical-console"]
    assert root["middlewares"] == ["rustfs-local-auth@file"] and root["priority"] == 100
    auth = http["middlewares"]["rustfs-local-auth"]["forwardAuth"]
    assert auth == {
        "address": f"https://{owner.CANONICAL}/outpost.goauthentik.io/auth/traefik",
        "trustForwardHeader": False,
        "tls": {"ca": "/fixture/tls.crt"},
    }
    assert "middlewares" not in graph["http"]
    for key, priority in [("outpost", 200), ("evidence", 150), ("public", 155)]:
        router = http["routers"]["rustfs-canonical-" + key]
        assert router["priority"] == priority and "middlewares" not in router
    with pytest.raises(ValueError, match="conflicting RustFS owner"):
        owner.extend({"http": http}, catalog)


def test_observed_idp_does_not_promote_pending_wall_or_shadow_password_owner() -> None:
    owner = bundle.authentik_fixture
    http = owner.render()["http"]
    routers = http["routers"]
    assert len(routers) == 9
    assert routers["idp-wall"]["rule"].endswith("PathPrefix(`/authwall`)")
    assert routers["idp-theme"]["rule"].endswith("PathPrefix(`/-/quiet-mono/v1/`)")
    assert routers["idp-root"]["service"] == "idp-authentik-server"
    for key, path in [
        ("signup", "/signup"),
        ("signup-slash", "/signup/"),
        ("signup-flow", "/if/flow/socrat-signup/"),
        ("signup-script", "/signup-validation.js"),
        ("password", "/change-password"),
        ("password-slash", "/change-password/"),
    ]:
        router = routers["idp-" + key]
        assert router["rule"] == f"Host(`{owner.HOST}`) && Path(`{path}`)"
        assert (
            router["priority"] == 160
            and router["service"] == "idp-password-self-service"
        )
    assert all("middlewares" not in router for router in routers.values())


def test_staged_syncthing_gateway_has_no_public_bypass():
    docs = bundle.manifests("syncthing")
    gateway = [d for d in docs if d["metadata"]["name"] == "syncthing-browser-oidc"]
    assert {d["kind"] for d in gateway} == {"Deployment", "Service"}
    service = next(d["spec"] for d in gateway if d["kind"] == "Service")
    assert service.get("type", "ClusterIP") == "ClusterIP"
    pod = next(d for d in gateway if d["kind"] == "Deployment")["spec"]["template"]
    assert service["selector"] == pod["metadata"]["labels"]
    args = pod["spec"]["containers"][0]["args"]
    assert "--allowed-group=syncthing-web-admins" in args
    assert "--code-challenge-method=S256" in args
    assert "--redirect-url=https://sync.socrat.alchemmist.xyz/oauth2/callback" in args
    assert not any(a.startswith("--skip-auth-") for a in args)
