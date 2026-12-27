"""Private compiler pins full owner renders; a valid single path cannot admit drift."""

import json
from copy import deepcopy
from pathlib import Path
from typing import cast

import pytest
import yaml

from ci.quality import closed_socrat_bot_paths as bot_owner
from ci.quality.closed_root_owners import CATALOG
from services.public_entry import (
    authentik_fixture,
    evidence_alias,
    litellm_fixture,
    n8n_fixture,
    netbird_fixture,
    rustfs_private,
    socrat_home_fixture,
)
from services.public_entry import native_bundle as bundle
from services.public_entry.evidence_alias import CANONICAL
from services.public_entry.route_bundle import compose

N8N_DENY_PRIORITY = 300
N8N_GENERIC_PRIORITY = 200
N8N_GENERIC_ROUTERS = 9
IDP_PASSWORD_PRIORITY = 160
IDP_ROUTER_COUNT = 9
EVIDENCE_ALIAS_PRIORITY = 150
PORTAL_READER_PRIORITY = 155
RUSTFS_CONSOLE_PRIORITY = 100
NETBIRD_GRPC_PRIORITY = 200
RUSTFS_OUTPOST_PRIORITY = 200


def _g(mapping: object) -> dict[str, object]:
    """Narrow one bundle-graph value to its mapping."""
    return cast("dict[str, object]", mapping)


def _mappings(mapping: object) -> list[dict[str, object]]:
    """Narrow one bundle-graph value to its list of mappings."""
    return cast("list[dict[str, object]]", mapping)


@pytest.mark.parametrize("owner", sorted(bundle.PINS))
def test_exact_owner_and_alias_set(owner: str) -> None:
    catalog = yaml.safe_load(CATALOG.read_text())
    docs = bundle.manifests(owner)
    fragment = _g(bundle.fragment(owner, docs, catalog)["http"])
    ns, _, hosts = bundle.TARGETS[owner]
    routers = _g(fragment["routers"])
    assert len(routers) == len(hosts)
    for host in hosts:
        route = _g(routers[host.replace(".", "-")])
        assert route["tls"] == {}
        assert route["entryPoints"] == ["websecure"]
        path = (
            "(Path(`/mcp`) || PathPrefix(`/mcp/`))" if owner == "grafana-mcp" else "PathPrefix(`/`)"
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
                160 if owner == "spi-triage" else len(str(route["rule"]).encode())
            )
        if host == "sync.socrat.alchemmist.xyz":
            assert route["service"] == "syncthing-browser-oidc"
            assert route["observability"] == {"accessLogs": False, "tracing": False}
        elif owner == "syncthing":
            assert route["service"] == "public-web-syncthing-" + host.split(".")[0]
    drift = deepcopy(docs)
    entry = next(obj for obj in drift if obj["kind"] == "Ingress")
    annotations = _g(_g(_g(entry["metadata"])["annotations"]))
    annotations["traefik.ingress.kubernetes.io/router.middlewares"] = "different@file"
    with pytest.raises(ValueError, match=bundle.DRIFT):
        bundle.fragment(owner, drift, catalog)
    catalog["hosts"][ns][next(iter(hosts))]["tlsSourceName"] = "foreign"
    with pytest.raises(ValueError, match=bundle.DRIFT):
        bundle.fragment(owner, docs, catalog)


def test_invalid_optional_archive_never_emits_partial_bundle(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    archive = tmp_path / "foreign.tgz"
    archive.write_bytes(b"not the pinned chart")
    with pytest.raises(ValueError, match="unreviewed Argo chart archive"):
        bundle.main(["--harbor-prefix-mode", "literal", "--argo-archive", str(archive)])
    assert capsys.readouterr().out == ""


def test_bot_root_does_not_absorb_other_paths() -> None:
    routes = _g(_g(bundle.bot_routes()["http"])["routers"])
    assert len(routes) == len(bot_owner.PATHS)
    assert str(_g(routes["bot-root"])["rule"]).endswith("Path(`/`)")
    for r in routes.values():
        router = _g(r)
        assert router["tls"] == {}
        assert router["entryPoints"] == ["websecure"]


def test_litellm_keeps_branding_exclusive_to_primary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = litellm_fixture
    graph = _g(owner.render()["http"])
    rs = _g(graph["routers"])
    assert _g(rs["litellm-branding"])["rule"] == (
        "Host(`llm.alchemmist.xyz`) && PathPrefix(`/branding/`)"
    )
    branding_priority = cast("int", _g(rs["litellm-branding"])["priority"])
    primary_priority = cast("int", _g(rs["litellm-primary"])["priority"])
    assert branding_priority > primary_priority
    assert _g(rs["litellm-branding"])["service"] == "litellm-branding"
    alias_service = _g(rs["litellm-alias"])["service"]
    assert alias_service == _g(rs["litellm-primary"])["service"] == "litellm"
    monkeypatch.setitem(owner.APPS, "litellm-infra", "0" * 64)
    with pytest.raises(ValueError, match=owner.DRIFT):
        owner.render()


def test_n8n_internal_deny_is_not_general_provider_access() -> None:
    graph = n8n_fixture.render()
    compose([graph])
    graph_http = _g(graph["http"])
    routers = _g(graph_http["routers"])
    deny = _g(routers["n8n-password-deny"])
    assert deny["priority"] == N8N_DENY_PRIORITY
    assert deny["service"] == "noop@internal"
    assert sum(_g(r)["priority"] == N8N_GENERIC_PRIORITY for r in routers.values()) == (
        N8N_GENERIC_ROUTERS
    )
    for key, value in [
        ("priority", 301),
        ("rule", "PathPrefix(`/`)"),
        ("service", "api@internal"),
    ]:
        changed = deepcopy(graph)
        deny_changed = _g(_g(_g(changed["http"])["routers"])["n8n-password-deny"])
        deny_changed[key] = value
        with pytest.raises(ValueError, match="invalid or unresolved"):
            compose([changed])


def test_evidence_alias_does_not_publish_console_or_s3() -> None:
    owner = evidence_alias
    catalog = yaml.safe_load(CATALOG.read_text())
    graph = _g(owner.render(catalog)["http"])
    (router,) = [_g(r) for r in _g(graph["routers"]).values()]
    assert router["rule"] == f"Host(`{owner.HOST}`) && PathPrefix(`/`)"
    assert router["priority"] == EVIDENCE_ALIAS_PRIORITY
    (service,) = [_g(v) for v in _g(graph["services"]).values()]
    assert _g(service["loadBalancer"])["servers"] == [
        {"url": "http://rustfs-gateway.identity.svc.cluster.local:8080"}
    ]
    del catalog["hosts"]["identity"][owner.CANONICAL]
    with pytest.raises(ValueError, match=owner.DRIFT):
        owner.render(catalog)


def test_combined_blog_names_share_only_the_reviewed_backend() -> None:
    routers = _g(_g(bundle.render()["http"])["routers"])
    for key, host in [
        ("blog-apex", "alchemmist.xyz"),
        ("blog-www", "www.alchemmist.xyz"),
    ]:
        blog = _g(routers[key])
        assert blog["rule"] == f"Host(`{host}`) && PathPrefix(`/`)"
        assert blog["service"] == "blog-native"


def test_portal_and_public_reader_cannot_fall_back_to_direct_object_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = socrat_home_fixture
    http = _g(owner.render()["http"])
    portal = _g(_g(http["routers"])["socrat-home-portal"])
    reader = _g(_g(http["routers"])["socrat-home-reader"])
    assert portal["rule"] == f"Host(`{owner.HOST}`) && PathPrefix(`/`)"
    assert reader["rule"] == f"Host(`{owner.HOST}`) && PathPrefix(`/public/`)"
    reader_priority = cast("int", reader["priority"])
    assert reader_priority == PORTAL_READER_PRIORITY
    assert reader_priority > cast("int", portal["priority"])
    services = _g(http["services"])
    portal_service = _g(services[str(reader["service"])])
    assert _g(portal_service["loadBalancer"])["servers"] == [
        {"url": "http://rustfs-public-reader.identity.svc.cluster.local:80"}
    ]

    def reject() -> None:
        msg = "reader drift"
        raise ValueError(msg)

    monkeypatch.setattr(owner, "verify_rustfs_owner", reject)
    with pytest.raises(ValueError, match="reader drift"):
        owner.render()


def test_quotes_override_only_the_portal_quote_prefix() -> None:
    owner = socrat_home_fixture
    http = _g(owner.render()["http"])
    graph = Path(__file__).resolve().parents[2] / "deploy/public-web/shared-candidate/routes.json"
    deployed = json.loads(graph.read_text())["http"]
    routers = _g(http["routers"])
    key = "socrat-home-moex"
    route = _g(routers[key])
    assert route == deployed["routers"][key]
    assert route["rule"] == f"Host(`{owner.HOST}`) && PathPrefix(`/quotes/`)"
    portal = _g(routers["socrat-home-portal"])
    assert cast("int", route["priority"]) > cast("int", portal["priority"])
    service = _g(_g(http["services"])[str(route["service"])])
    assert service == deployed["services"][key]
    assert _g(service["loadBalancer"])["servers"] == [
        {"url": "http://moex.automation.svc.cluster.local:80"}
    ]


def test_netbird_preserves_h2c_and_exact_relay_priority() -> None:
    owner = netbird_fixture
    http = _g(owner.render()["http"])
    rs = _g(http["routers"])
    assert all(f"Host(`{owner.HOST}`)" in str(_g(r)["rule"]) for r in rs.values())
    for i in (0, 1):
        grpc = _g(rs[f"netbird-grpc-{i}"])
        assert grpc["priority"] == NETBIRD_GRPC_PRIORITY
        grpc_service = _g(_g(http["services"])[str(grpc["service"])])
        grpc_lb = _g(grpc_service["loadBalancer"])
        assert grpc_lb["servers"] == [
            {"url": "h2c://netbird-edge-forwarder-grpc.identity.svc.cluster.local:8082"}
        ]
    exact = _g(rs["netbird-relay-home-0"])
    prefix = _g(rs["netbird-http-1"])
    assert str(exact["rule"]).endswith("Path(`/relay`)")
    assert str(prefix["rule"]).endswith("PathPrefix(`/relay`)")
    assert cast("int", exact["priority"]) > cast("int", prefix["priority"])
    assert exact["service"] != prefix["service"]
    assert "netbird-relay-vps" not in _g(http["services"])


def test_rustfs_fixture_is_an_indivisible_private_auth_graph() -> None:
    owner = rustfs_private
    catalog = yaml.safe_load(CATALOG.read_text())
    graph = cast("dict[str, object]", bundle.render())
    http = _g(owner.extend(graph, catalog)["http"])
    root = _g(_g(http["routers"])["rustfs-canonical-console"])
    assert root["middlewares"] == ["rustfs-local-auth@file"]
    assert root["priority"] == RUSTFS_CONSOLE_PRIORITY
    auth = _g(_g(_g(http["middlewares"])["rustfs-local-auth"])["forwardAuth"])
    assert auth == {
        "address": f"https://{CANONICAL}/outpost.goauthentik.io/auth/traefik",
        "trustForwardHeader": False,
        "tls": {"ca": "/fixture/tls.crt"},
    }
    assert "middlewares" not in _g(graph["http"])
    for key, priority in [
        ("outpost", RUSTFS_OUTPOST_PRIORITY),
        ("evidence", EVIDENCE_ALIAS_PRIORITY),
        ("public", PORTAL_READER_PRIORITY),
    ]:
        router = _g(_g(http["routers"])["rustfs-canonical-" + key])
        assert router["priority"] == priority
        assert "middlewares" not in router
    with pytest.raises(ValueError, match="conflicting RustFS owner"):
        owner.extend({"http": http}, catalog)


def test_observed_idp_does_not_promote_pending_wall_or_shadow_password_owner() -> None:
    owner = authentik_fixture
    http = _g(owner.render()["http"])
    routers = _g(http["routers"])
    assert len(routers) == IDP_ROUTER_COUNT
    assert str(_g(routers["idp-wall"])["rule"]).endswith("PathPrefix(`/authwall`)")
    assert str(_g(routers["idp-theme"])["rule"]).endswith("PathPrefix(`/-/quiet-mono/v1/`)")
    assert _g(routers["idp-root"])["service"] == "idp-authentik-server"
    for key, path in [
        ("signup", "/signup"),
        ("signup-slash", "/signup/"),
        ("signup-flow", "/if/flow/socrat-signup/"),
        ("signup-script", "/signup-validation.js"),
        ("password", "/change-password"),
        ("password-slash", "/change-password/"),
    ]:
        router = _g(routers["idp-" + key])
        assert router["rule"] == f"Host(`{owner.HOST}`) && Path(`{path}`)"
        assert router["priority"] == IDP_PASSWORD_PRIORITY
        assert router["service"] == "idp-password-self-service"
    for r in routers.values():
        assert "middlewares" not in _g(r)


def test_staged_syncthing_gateway_has_no_public_bypass() -> None:
    docs = bundle.manifests("syncthing")
    gateway = [d for d in docs if _g(d["metadata"])["name"] == "syncthing-browser-oidc"]
    assert {d["kind"] for d in gateway} == {"Deployment", "Service"}
    service = _g(next(d["spec"] for d in gateway if d["kind"] == "Service"))
    assert service.get("type", "ClusterIP") == "ClusterIP"
    deployment = _g(next(d for d in gateway if d["kind"] == "Deployment")["spec"])
    pod = _g(deployment["template"])
    assert service["selector"] == _g(pod["metadata"])["labels"]
    containers = _mappings(_g(pod["spec"])["containers"])
    container = containers[0]
    args = cast("list[str]", container["args"])
    assert "--allowed-group=syncthing-web-admins" in args
    assert "--code-challenge-method=S256" in args
    assert "--redirect-url=https://sync.socrat.alchemmist.xyz/oauth2/callback" in args
    assert not any(a.startswith("--skip-auth-") for a in args)


def test_bot_owner_still_rejects_unreviewed_render_drift(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Refreshing an approved witness placement cannot relax the full owner pin."""
    docs = deepcopy(bot_owner.render())
    deployment = next(
        obj
        for obj in docs
        if obj["kind"] == "Deployment"
        and _g(obj["metadata"])["name"] == "socrat-telegram-path-control"
    )
    pod = _g(_g(_g(deployment["spec"])["template"])["spec"])
    pod["nodeSelector"] = {"kubernetes.io/hostname": "unreviewed-node"}
    monkeypatch.setattr(bot_owner, "render", lambda: docs)
    with pytest.raises(ValueError, match=bundle.DRIFT):
        bundle.bot_routes()
