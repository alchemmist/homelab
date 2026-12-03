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
        if owner == "syncthing":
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
