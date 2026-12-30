"""Guard the NL watch/RBAC boundary against undeclared rendered Ingress hosts."""

import hashlib
import re
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Iterator

import pytest
import yaml

from ci.quality.charts import ManifestLoader, argocd_targets, render
from ci.quality.public_web import CATALOG, ROOT, VALUES

type Doc = dict[str, object]


def _g(value: object) -> Doc:
    """Narrow one decoded mapping."""
    return cast("Doc", value)


def _l(value: object) -> "list[object]":
    """Narrow one decoded list."""
    return cast("list[object]", value)


def _load_ordered(text: str) -> object:
    """Decode YAML through the duplicate-rejecting safe loader."""
    loader = ManifestLoader(text)
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


REGISTRY: Doc = _g(_load_ordered(CATALOG.read_text()))
CAT: Doc = _g(REGISTRY["hosts"])
WATCH = set(cast("list[str]", _g(yaml.safe_load(VALUES.read_text()))["watchNamespaces"]))

TLS_SOURCE_MAX_CHARS = 253
DNS_LABEL_RE = r"[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?"

KOSM_PUBLIC_HOSTS = {
    ("kosm-test", "kosm-public-api"): {
        "api.kosm.socrat.alchemmist.xyz",
        "canary.kosm.socrat.alchemmist.xyz",
    },
    ("kosm-test", "kosm-mcp"): {"mcp.kosm.socrat.alchemmist.xyz"},
}

HOME_ONLY = {
    ("monori-dev", "monori"): "dev.monori.alchemmist.xyz",
    ("boardgames", "boardgames"): "antropophag.ru",
    ("boardgames", "boardgames-www"): "www.antropophag.ru",
    (
        "monori-beta",
        "monori-rollout-status",
    ): "monori-rollout-status.kosm.socrat.alchemmist.xyz",
    (
        "wishlist-beta",
        "wishlist-rollout-status",
    ): "wishlist-rollout-status.kosm.socrat.alchemmist.xyz",
    ("mariadb", "phpmyadmin"): "mariadb.socrat.alchemmist.xyz",
    ("postgres", "pgadmin"): "pg.socrat.alchemmist.xyz",
    ("redis", "redisinsight"): "redis.socrat.alchemmist.xyz",
    ("tavrik", "tavrik"): "tavrik.antropophag.ru",
}


def fleet_http01(doc: Doc) -> bool:
    """Admit only the exact solver prefix through the bridge, never app HTTPS.

    sync.socrat.alchemmist.xyz remains HTTP-01 only until the browser
    cutover.
    """
    if _g(doc["metadata"]).get("name") != "entrance-fleet-challenge":
        return False
    assert _g(doc["metadata"])["namespace"] == "traefik-edge"
    assert _g(doc["metadata"])["annotations"] == {
        "traefik.ingress.kubernetes.io/router.entrypoints": "web"
    }
    hosts = sorted(
        {
            host
            for entries in CAT.values()
            for host, policy in _g(entries).items()
            if _g(policy)["dns"] == "managed"
        }
        - {"alchemmist.xyz", "www.alchemmist.xyz", "monori.alchemmist.xyz"}
        | {"sync.socrat.alchemmist.xyz"}
    )
    assert doc["spec"] == {
        "ingressClassName": "traefik",
        "rules": [
            {
                "host": host,
                "http": {
                    "paths": [
                        {
                            "path": "/.well-known/acme-challenge/",
                            "pathType": "Prefix",
                            "backend": {
                                "service": {
                                    "name": "entrance-fleet-challenge",
                                    "port": {"number": 8080},
                                }
                            },
                        }
                    ]
                },
            }
            for host in hosts
        ],
    }
    return True


def check_ingress(doc: Doc, fallback: str) -> None:
    """Reject unknown hosts, catch-all routes and unscoped TLS in catalog namespaces.

    HOME_ONLY routes are explicitly approved to exist only on HOME; an
    NL watch is never granted for them.
    """
    if doc.get("kind") != "Ingress":
        return
    if fleet_http01(doc):
        return
    metadata = _g(doc["metadata"])
    ns = metadata.get("namespace", fallback)
    spec = _g(doc["spec"])
    key = (ns, metadata.get("name"))
    if key in KOSM_PUBLIC_HOSTS:
        allowed = KOSM_PUBLIC_HOSTS[key]
        (tls,) = _l(spec["tls"])
        assert _g(tls)["secretName"] == "kosm-wildcard-tls"
        assert set(_l(_g(tls)["hosts"])) == allowed
    elif ns not in CAT:
        assert ns not in WATCH, ("undeclared ingress", key)
        assert key in HOME_ONLY, ("undeclared ingress", key)
        allowed = {HOME_ONLY[key]}
    else:
        allowed = {
            host
            for host, policy in _g(CAT[ns]).items()
            if _g(policy).get("route", "web") in {"web", "vpn-transit", "fixed-relay"}
        }
    assert "defaultBackend" not in spec
    assert spec.get("rules"), (ns, metadata)
    for rule in _l(spec["rules"]):
        assert _g(rule).get("host") in allowed, (ns, _g(rule).get("host"))
    for tls in _l(spec.get("tls", [])):
        entry = _g(tls)
        hosts = _l(entry["hosts"]) if entry.get("hosts") is not None else []
        assert entry.get("hosts") is not None, (ns, entry.get("hosts"))
        assert set(hosts) <= allowed, (ns, entry.get("hosts"))


def test_catalog_scope() -> None:
    """Retain separate VPN ownership, the external school zone and exact hostnames."""
    assert set(CAT) >= WATCH
    for hosts in CAT.values():
        for host, policy in _g(hosts).items():
            assert re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host)
            record = _g(policy)
            assert set(record) <= {"dns", "route", "tlsSourceName"}
            if "tlsSourceName" in record:
                assert record.get("route", "web") == "web"
                source = cast("str", record["tlsSourceName"])
                assert len(source) <= TLS_SOURCE_MAX_CHARS
                assert all(re.fullmatch(DNS_LABEL_RE, label) for label in source.split("."))
            assert record.get("route", "web") in {
                "web",
                "reserved",
                "vpn-transit",
                "fixed-relay",
            }
            assert record["dns"] in {"static", "managed", "external"}
    assert _g(_g(CAT["traefik-edge"])["vpn.alchemmist.xyz"])["route"] == "vpn-transit"
    assert _g(_g(CAT["schoolbot"])["bot.sch1357.ru"])["dns"] == "external"
    assert not WATCH.intersection({"postgres", "redis", "schoolbot", "rustfs", "netbird-pilot"})


def test_effective_nl_discovery_scope() -> None:
    """Check production Helm overrides cannot widen the watch or namespace RBAC."""
    targets, _ = argocd_targets()
    nl_targets = [target for target in targets if target["chart"] == ROOT / "charts/traefik-edge"]
    assert nl_targets
    for target in nl_targets:
        rendered = render(target)
        assert rendered is not None
        docs = rendered
        release = target["release"]
        approved = WATCH
        for kind in ("Role", "RoleBinding"):
            assert {
                _g(_g(doc)["metadata"])["namespace"]
                for doc in docs
                if _g(doc)["kind"] == kind and _g(_g(doc)["metadata"])["name"] == release
            } == approved
        (deployment,) = [
            doc
            for doc in docs
            if _g(doc)["kind"] == "Deployment" and _g(_g(doc)["metadata"])["name"] == release
        ]
        containers = _l(_g(_g(_g(_g(deployment)["spec"])["template"])["spec"])["containers"])
        (controller,) = [
            container for container in containers if _g(container)["name"] == "traefik"
        ]
        prefix = "--providers.kubernetesingress.namespaces="
        (scope,) = [
            str(arg).removeprefix(prefix)
            for arg in _l(_g(controller)["args"])
            if str(arg).startswith(prefix)
        ]
        assert set(scope.split(",")) == approved


def _manifest_files(path: Path, *, recurse: bool) -> "list[Path]":
    """List YAML/JSON manifest files directly in or below one directory."""
    files = path.rglob("*") if recurse else path.iterdir()
    return sorted(f for f in files if f.is_file() and f.suffix in {".yaml", ".yml", ".json"})


def test_recursive_ingress_scope(tmp_path: Path) -> None:
    """Nested manifests belong to recursive sources, not their shallow neighbors."""
    nested = tmp_path / "tenant"
    nested.mkdir()
    files = [nested / ("ui" + ext) for ext in (".yaml", ".yml", ".json")]
    for file in files:
        file.touch()
    assert _manifest_files(tmp_path, recurse=False) == []
    assert _manifest_files(tmp_path, recurse=True) == sorted(files)
    with pytest.raises(AssertionError):
        check_ingress(
            {
                "kind": "Ingress",
                "metadata": {"name": "phpmyadmin"},
                "spec": {"rules": [{"host": "other.socrat.alchemmist.xyz"}]},
            },
            "mariadb",
        )


def _rendered_documents() -> "Iterator[tuple[Doc, str]]":
    """Yield locally rendered chart documents with their release namespace."""
    targets, _ = argocd_targets()
    for target in targets:
        rendered = render(target)
        assert rendered is not None, target["id"]
        for doc in rendered:
            yield doc, target["namespace"]


def _kustomized_documents(path: Path, destination: Doc) -> "Iterator[tuple[Doc, str]]":
    """Yield documents from kubectl kustomize output for one raw-manifest path."""
    rendered = subprocess.check_output(["kubectl", "kustomize", str(path)], text=True)
    for raw_doc in yaml.safe_load_all(rendered):
        assert raw_doc is not None
        doc = _g(raw_doc)
        assert bool(doc["apiVersion"])
        assert bool(doc["kind"])
        yield doc, str(destination["namespace"])


def _reviewed_kueue_overlay(path: Path) -> bool:
    """Recognize the pinned external overlay reviewed without Ingresses or issuer aliases."""
    if path != ROOT / "deploy/platform/socrat-compute-kueue":
        return False

    fingerprint = hashlib.sha256()
    for file in sorted(path.glob("*.yaml")):
        fingerprint.update(file.name.encode() + b"\0" + file.read_bytes() + b"\0")
    reviewed = "c96c2623fa93faec7442b2405e186a0ddd61cea1ccb56ad052b19e28b4fe8a84"
    assert fingerprint.hexdigest() == reviewed, (
        "Review the complete Kueue render for Ingresses and issuer aliases before updating the pin."
    )
    return True


def _argocd_app_documents() -> "Iterator[tuple[Doc, str]]":
    """Yield documents from Argo apps that consume raw or kustomized manifests."""
    for app in (ROOT / "deploy/argocd/apps").glob("*.yaml"):
        spec = _g(_g(yaml.safe_load(app.read_text()))["spec"])
        sources = spec.get("sources")
        if sources is not None:
            source_list = _l(sources)
        else:
            fallback = spec.get("source")
            source_list = [fallback] if fallback is not None else []
        for raw_src in source_list:
            src = _g(raw_src)
            if not src.get("path"):
                continue
            path = ROOT / str(src["path"])
            if (path / "Chart.yaml").exists() or _reviewed_kueue_overlay(path):
                continue
            destination = _g(spec["destination"])
            if (path / "kustomization.yaml").is_file():
                yield from _kustomized_documents(path, destination)
                continue
            for file in _manifest_files(
                path, recurse=_g(src.get("directory", {})).get("recurse") is True
            ):
                for raw_doc in yaml.safe_load_all(file.read_text()):
                    if raw_doc is not None:
                        yield _g(raw_doc), str(destination["namespace"])


def production_documents() -> "Iterator[tuple[Doc, str]]":
    """Inspect local Argo charts with their actual release names and production values."""
    yield from _rendered_documents()
    yield from _argocd_app_documents()


POD_SPEC_PATH: "dict[str, tuple[str, ...]]" = {
    "Pod": (),
    "Deployment": ("template", "spec"),
    "ReplicaSet": ("template", "spec"),
    "ReplicationController": ("template", "spec"),
    "DaemonSet": ("template", "spec"),
    "StatefulSet": ("template", "spec"),
    "Job": ("template", "spec"),
    "CronJob": ("jobTemplate", "spec", "template", "spec"),
}


def check_issuer_dns(doc: Doc, namespace: str) -> None:
    """Check actual Pod specs, not chart value names or unrelated ConfigMap strings.

    The observer's verified private IdP route is exempted from the
    public-pinning ban because it is independent of its native API
    path; see the observer canary in
    docs/plans/private-kubernetes-api-ha.md.
    """
    kind = doc["kind"]
    if kind == "List":
        for item in _l(doc["items"]):
            check_issuer_dns(_g(item), namespace)
    if kind not in POD_SPEC_PATH:
        return
    spec = _g(doc["spec"])
    for key in POD_SPEC_PATH[kind]:
        spec = _g(spec[key])
    if (
        namespace == "cattle-system"
        and kind == "CronJob"
        and _g(doc["metadata"]).get("name") == "observer-membership"
        and _g(doc["metadata"]).get("namespace", namespace) == namespace
        and spec.get("serviceAccountName") == "observer-membership"
    ):
        assert spec.get("hostAliases") == [
            {"ip": "10.43.25.232", "hostnames": ["auth.socrat.alchemmist.xyz"]}
        ], "observer private issuer route drift"
        return
    for alias in _l(spec.get("hostAliases", [])):
        for name in _l(_g(alias)["hostnames"]):
            assert str(name).lower().rstrip(".") != "auth.socrat.alchemmist.xyz", (
                "pinned issuer",
                namespace,
                kind,
                doc["metadata"],
            )


def test_rendered_issuer_dns() -> None:
    """Catch template-only aliases even when the values registry is empty."""
    for doc, namespace in production_documents():
        check_issuer_dns(doc, namespace)


@pytest.mark.parametrize("kind", POD_SPEC_PATH)
def test_issuer_alias_rejected_in_pod_templates(kind: str) -> None:
    """Reject the pinned issuer alias inside every Pod-bearing template kind."""
    spec: Doc = {"hostAliases": [{"ip": "192.0.2.1", "hostnames": ["AUTH.socrat.alchemmist.xyz."]}]}
    for key in reversed(POD_SPEC_PATH[kind]):
        spec = {key: spec}
    doc: Doc = {"kind": kind, "metadata": {"name": "fixture"}, "spec": spec}
    with pytest.raises(AssertionError, match="pinned issuer"):
        check_issuer_dns({"kind": "List", "items": [doc]}, "fixture")


def test_public_ingresses() -> None:
    """Validate every rendered public Ingress against the declared host catalog."""
    for doc, namespace in production_documents():
        check_ingress(doc, namespace)


def test_boardgames_http_redirect() -> None:
    """Keep the HOME-only redirect off solver paths and away from application backends."""
    resources: dict[str, Doc] = {}
    for doc, namespace in _argocd_app_documents():
        kind = str(doc["kind"])
        if namespace != "boardgames" or kind not in {"IngressRoute", "Middleware"}:
            continue
        assert kind not in resources
        assert doc["apiVersion"] == "traefik.io/v1alpha1"
        resources[kind] = doc
    route = resources["IngressRoute"]
    assert route["metadata"] == {"name": "boardgames-http"}
    assert route["spec"] == {
        "ingressClassName": "traefik",
        "entryPoints": ["web"],
        "routes": [
            {
                "kind": "Rule",
                "match": (
                    "(Host(`antropophag.ru`) || Host(`www.antropophag.ru`)) && "
                    "!PathPrefix(`/.well-known/acme-challenge/`)"
                ),
                "middlewares": [{"name": "boardgames-https"}],
                "services": [{"name": "noop@internal", "kind": "TraefikService"}],
            }
        ],
    }
    middleware = resources["Middleware"]
    assert middleware["metadata"] == {"name": "boardgames-https"}
    assert middleware["spec"] == {
        "redirectRegex": {
            "regex": "^http://[^/]+(/.*)$",
            "replacement": "https://www.antropophag.ru${1}",
            "permanent": True,
        }
    }


def test_public_https() -> None:
    """Require an explicit HTTPS route and certificate reference per public host.

    HOME_ONLY values are merged in as str hostnames only. ACME
    presentation traffic is intentionally plain HTTP and is not HTTPS
    coverage; only that complete path/owner/backend/entrypoint contract
    is admitted. Argo CD is an upstream chart, not part of the local
    Helm render set.
    """
    expected = {
        host
        for hosts in CAT.values()
        for host, policy in _g(hosts).items()
        if _g(policy).get("route", "web") == "web"
    }
    expected.update(HOME_ONLY.values())
    for hosts in KOSM_PUBLIC_HOSTS.values():
        expected.update(hosts)
    routes: set[str] = set()
    certificates: set[str] = set()
    errors: list[str] = []
    for doc, namespace in production_documents():
        if doc["kind"] != "Ingress":
            continue
        metadata = _g(doc["metadata"])
        spec = _g(doc["spec"])
        raw_annotations = metadata.get("annotations")
        annotations: Doc = _g(raw_annotations) if raw_annotations is not None else {}
        if fleet_http01(doc):
            continue
        challenges = {
            "entrance-monori-challenge": ("monori", "monori.alchemmist.xyz"),
            "entrance-blog-apex-challenge": ("blog", "alchemmist.xyz"),
            "entrance-blog-www-challenge": ("blog", "www.alchemmist.xyz"),
        }
        bridge = metadata["name"]
        if bridge in challenges:
            owner, challenge_host = challenges[bridge]
            assert metadata["namespace"] == owner
            assert annotations == {"traefik.ingress.kubernetes.io/router.entrypoints": "web"}
            assert spec == {
                "ingressClassName": "traefik",
                "rules": [
                    {
                        "host": challenge_host,
                        "http": {
                            "paths": [
                                {
                                    "path": "/.well-known/acme-challenge/",
                                    "pathType": "Prefix",
                                    "backend": {
                                        "service": {
                                            "name": bridge,
                                            "port": {"number": 8080},
                                        }
                                    },
                                }
                            ]
                        },
                    }
                ],
            }
            continue
        secured = {
            str(host)
            for tls in _l(spec.get("tls", []))
            if _g(tls).get("secretName")
            for host in _l(_g(tls)["hosts"])
        }
        certificates.update(secured)
        shared_tls = (
            annotations.get("traefik.ingress.kubernetes.io/router.tls") == "true"
            and annotations.get("traefik.ingress.kubernetes.io/router.entrypoints") == "websecure"
        )
        for rule in _l(spec.get("rules", [])):
            host = _g(rule).get("host")
            if host:
                routes.add(str(host))
                if host not in secured and not shared_tls:
                    errors.append(
                        f"{namespace}/{metadata['name']}: {host} lacks explicit HTTPS routing"
                    )
    app = _g(yaml.safe_load((ROOT / "deploy/argocd/apps/argo-cd.yaml").read_text()))
    source = next(
        _g(src) for src in _l(_g(app["spec"])["sources"]) if _g(src).get("chart") == "argo-cd"
    )
    (path,) = _l(_g(source["helm"])["valueFiles"])
    argo_values = _g(yaml.safe_load((ROOT / str(path).removeprefix("$values/")).read_text()))
    ingress = _g(_g(argo_values["server"])["ingress"])
    if ingress["enabled"] and ingress.get("tls") is True:
        routes.add(str(ingress["hostname"]))
        certificates.add(str(ingress["hostname"]))
    errors.extend(f"{host}: no HTTPS route" for host in sorted(expected - routes))
    errors.extend(
        f"{host}: no TLS certificate reference"
        for host in sorted((expected | routes) - certificates)
    )
    assert not errors, "\n".join(errors)


@pytest.mark.parametrize("host", ["*.alchemmist.xyz", "private.alchemmist.xyz", None])
def test_unlisted_hosts_fail(host: str | None) -> None:
    """A namespace watch is not permission to serve arbitrary names."""
    with pytest.raises(AssertionError):
        check_ingress(
            {"kind": "Ingress", "metadata": {}, "spec": {"rules": [{"host": host}]}},
            "blog",
        )


def test_unknown_namespace_fails() -> None:
    """A renamed or new namespace must not silently bypass host validation."""
    with pytest.raises(AssertionError, match="undeclared ingress"):
        check_ingress(
            {
                "kind": "Ingress",
                "metadata": {},
                "spec": {"rules": [{"host": "alchemmist.xyz"}]},
            },
            "blog-extra",
        )
